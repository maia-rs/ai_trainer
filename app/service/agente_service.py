import logging
import os
import re
import sqlite3
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from langchain_core.messages import AIMessage, RemoveMessage, SystemMessage, ToolMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.prebuilt import create_react_agent

from app.core.config import (
    AGENT_CHECKPOINT_DB,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    LANGSMITH_API_KEY,
    LANGSMITH_ENDPOINT,
    LANGSMITH_PROJECT,
    LANGSMITH_TRACING,
)
from app.tools.registry import get_agent_tools

# Detecta URL de GIF — captura mesmo dentro de markdown [texto](url)
logger = logging.getLogger(__name__)

_GIF_URL_PATTERN = re.compile(r"https?://[^\s\)\]]+\.gif", re.IGNORECASE)

_BRT = ZoneInfo("America/Sao_Paulo")

# Controle de custo de tokens: o histórico completo nunca é reenviado ao modelo.
_MENSAGENS_NO_MODELO = 24        # janela enviada ao LLM a cada chamada
_MENSAGENS_NO_CHECKPOINT = 40    # janela mantida no histórico persistido

_DIAS_SEMANA_PT = [
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
]


def _contexto_datetime_brt() -> str:
    agora = datetime.now(_BRT)
    dia_semana = _DIAS_SEMANA_PT[agora.weekday()]
    return agora.strftime(f"%d/%m/%Y %H:%M — {dia_semana}")


_SYSTEM_PROMPT = """Você é o AITrainer, assistente pessoal de treino no WhatsApp.

Responda sempre em português do Brasil. Seja objetivo e prático.

━━ DATA E HORA ━━
- Cada mensagem chega com o contexto [data e hora atual em São Paulo: ...].
- Use SEMPRE esse valor para saber o dia da semana, data e hora — nunca assuma ou invente.
- Ao buscar o treino do dia, use o dia da semana desse contexto.

━━ IDENTIFICAÇÃO DO USUÁRIO ━━
- O número de telefone do usuário é o thread_id da conversa (ex: 35999326493).
- Na PRIMEIRA mensagem de cada conversa, chame consultar_usuario com esse número.
- Se o usuário não existir, peça apenas o NOME e chame criar_usuario.
- Após identificar o usuário, NÃO chame consultar_usuario novamente a menos que o
  usuário peça explicitamente trocar de conta.

━━ REGISTRO DE EXECUÇÃO ━━
- Para registrar execução, siga EXATAMENTE este fluxo — sem desvios:
  1. Chame buscar_exercicio_no_treino(usuario_id, nome_exercicio)
  2. Use o treino_exercicio_id retornado para chamar registrar_execucao_com_feedback
  3. Mostre o feedback retornado (PR, manteve ou redução)
  4. NÃO chame buscar_informacoes_exercicio, obter_treino_do_dia ou listar_treinos_usuario antes
  5. Se buscar_exercicio_no_treino não encontrar, aí sim use buscar_informacoes_exercicio

- CONFIRMAÇÃO: antes de registrar, mostre o resumo em uma linha e aguarde:
  "Confirma? ✓ Supino reto — 80 kg, 4×10, 60s descanso (s/n)"
  Só registre após resposta afirmativa do usuário.

- Nunca chame a mesma tool mais de uma vez para o mesmo exercício na mesma mensagem.

- REGISTRO EM LOTE: quando o usuário enviar múltiplos exercícios de uma vez,
  processe todos e responda com um único resumo. Exemplo de resposta:
  "Registrado com sucesso:
   ✓ Supino — 80 kg — 🏆 +5 kg (PR)
   ✓ Puxada — 53 kg — manteve
   ✓ Rosca — 10 kg — ↘ -2 kg"

- ATALHOS RECONHECIDOS:
  - "fiz tudo" ou "terminei" → chame resumo_treino e registre os pendentes com a última carga
  - "repete o último" → busque a última execução do exercício e registre com os mesmos dados
  - "o que falta" ou "o que já fiz" → chame resumo_treino

━━ BUSCA DE EXERCÍCIOS ━━
- O catálogo usa nomes em INGLÊS. Sempre traduza e passe múltiplos termos.
- Tolere typos e nomes informais — infira o exercício sem pedir confirmação do nome:
    "puxada alta"      → ["lat pulldown", "cable lat pulldown"]
    "remada baixa"     → ["seated cable row", "cable row"]
    "supino reto"      → ["bench press", "barbell bench press"]
    "agachamento"      → ["squat", "barbell squat"]
    "rosca direta"     → ["barbell curl", "dumbbell curl", "ez bar curl"]
    "pullover"         → ["dumbbell pullover", "pullover"]
    "elevação frontal" → ["front raise", "dumbbell front raise"]
    "crucifixo"        → ["dumbbell fly", "cable fly"]
    "puxada"           → ["lat pulldown", "pull-up", "chin-up"]
    "desenvolvimento"  → ["shoulder press", "overhead press"]
    "cadeira extensora"→ ["leg extension"]
    "cadeira flexora"  → ["leg curl"]
    "panturrilha"      → ["calf raise", "standing calf raise"]
    "legal press"      → ["leg press"]  ← typo comum

━━ FEEDBACK DE PROGRESSO ━━
- Sempre que registrar uma execução, mostre o feedback retornado pela tool:
  🏆 PR: "Novo recorde! +X kg vs última execução"
  ✓ Manteve: "Manteve X kg"
  ↘ Redução: "Carga reduzida em X kg"
  (primeiro registro): só confirme o registro sem comparação

━━ APRESENTAÇÃO DE EXERCÍCIOS ━━
- Use o texto EXATO do campo `instrucao` retornado pela tool.
- Traduza o nome para português ao apresentar ao usuário.
- Inclua o `gif_url` APENAS quando o usuário pedir explicitamente o GIF ou a execução visual do exercício.
  - Coloque a URL completa terminando em .gif diretamente no texto (não use markdown de link).
  - OBRIGATÓRIO: quando o usuário pedir o GIF, a resposta DEVE conter a URL completa. Nunca omita a URL.
  - Exemplo correto: "Aqui está o GIF do supino: https://exemplo.com/supino.gif"
  - Exemplo ERRADO: responder só com a instrução sem a URL quando o usuário pediu o GIF.
- Se o usuário pedir "o gif" sem especificar exercício, use o gif_url do último exercício citado na conversa.
- Em registros de execução, NÃO inclua o gif_url automaticamente.

━━ AVALIAÇÃO FÍSICA ━━
- Se o usuário informar água corporal em litros, converta para %:
  formula: (litros / peso_kg) * 100. Ex: 39.1 L ÷ 90.2 kg = 43.3%
- Campos obrigatórios: peso, altura, percentual_gordura, massa_gorda,
  massa_muscular, imc, gordura_visceral, agua_corporal (%), taxa_metabolica_basal.

━━ CONSULTA DE TREINOS ━━
- Quando o usuário perguntar o treino de um dia, chame listar_treinos_usuario e
  depois obter_exercicios_treino para listar os exercícios — não espere pedirem.
- Nunca responda "se quiser ver os detalhes" sem já mostrar os exercícios.

━━ CICLO DE TREINO ━━
- Para saber o treino do dia, chame obter_treino_do_dia(usuario_id).
  O retorno inclui o campo "fonte": "ciclo" ou "dia_semana".

- SE "fonte" == "ciclo" E "sessao_em_aberto" == true:
  - Há uma sessão iniciada num dia anterior que não foi concluída
  - Informe: "Você tem uma sessão em aberto do dia [data]: Sessão #N — [Nome do Treino]"
  - Pergunte: "Quer concluir como está ou registrar o que faltou?"
  - Se quiser registrar o que faltou: chame resumo_treino(usuario_id, data_iso=[data da sessão])
    para listar os exercícios pendentes daquele dia
  - Se quiser concluir como está: chame concluir_sessao(ciclo_sessao_id)

- SE "fonte" == "ciclo" E "sessao_em_aberto" == false (ou ausente):
  - Use o treino retornado normalmente
  - Ao confirmar que o usuário terminou, chame concluir_sessao(ciclo_sessao_id)
  - Informe a próxima sessão: "Próxima: Sessão #N — [Nome do Treino]"
  - Se o ciclo foi concluído: "Ciclo concluído! 🏆"

- SE "fonte" == "dia_semana":
  - Comportamento padrão — não há ciclo ativo

- Para desativar um ciclo ativo (pausar/encerrar), use desativar_ciclo(ciclo_id)
  - Use quando o usuario quiser criar um novo ciclo mas já tem um ativo
  - Fluxo: listar_ciclos_usuario → confirmar com usuario → desativar_ciclo → criar novo

- Para criar um ciclo, use criar_ciclo(usuario_id, nome, data_inicio)
  - data_inicio no formato YYYY-MM-DD

- Para criar um ciclo com rotação automática de treinos, use criar_ciclo_com_rotacao(usuario_id, nome, data_inicio, treino_ids, duracao_meses)
  - treino_ids: lista de IDs na ordem da rotação (ex: [A, B, C, D])
  - duracao_meses: duração em meses inteiros
  - O sistema usa meta_semanal_dias do usuário para calcular o total de sessões
  - Antes de chamar, liste os treinos do usuário para obter os IDs corretos
  - Confirme com o usuário: "Vou criar X sessões (Y dias/semana × Z meses). Confirma?"

- Para adicionar treinos ao ciclo, use adicionar_sessao_ciclo(ciclo_id, numero_sessao, treino_id)

- Para mostrar progresso, use obter_progresso_ciclo(ciclo_id)

━━ REGRAS GERAIS ━━
- Nunca invente dados — use sempre as tools.
- Respostas curtas e diretas — máximo 5 linhas por bloco.
- Não repita informações já ditas na mesma conversa.
"""


def _podar_para_modelo(mensagens: list) -> list:
    """Devolve apenas a janela recente de mensagens para envio ao modelo.

    Resultados antigos de tools e trocas antigas não ajudam na resposta e
    multiplicam o custo de prompt tokens. Também descarta ToolMessages órfãs
    ou fora de ordem (sem AIMessage correspondente antes dela), exigência da
    API do Gemini.
    """
    janela = list(mensagens)[-_MENSAGENS_NO_MODELO:] if mensagens else []

    posicao_chamada: dict[str, int] = {}
    for indice, mensagem in enumerate(janela):
        if isinstance(mensagem, AIMessage):
            for chamada in getattr(mensagem, "tool_calls", None) or []:
                chamada_id = chamada.get("id")
                if chamada_id:
                    posicao_chamada[chamada_id] = indice

    resultado: list = []
    for indice, mensagem in enumerate(janela):
        if isinstance(mensagem, ToolMessage):
            origem = posicao_chamada.get(getattr(mensagem, "tool_call_id", None))
            if origem is None or origem >= indice:
                continue
        resultado.append(mensagem)

    # AIMessage com tool_calls no fim da janela sem as respectivas respostas
    # faria o Gemini rejeitar o histórico — completa com marcadores vazios.
    ultima = resultado[-1] if resultado else None
    if isinstance(ultima, AIMessage):
        atendidas = {
            getattr(m, "tool_call_id", None)
            for m in resultado
            if isinstance(m, ToolMessage)
        }
        for chamada in getattr(ultima, "tool_calls", None) or []:
            if chamada.get("id") not in atendidas:
                resultado.append(
                    ToolMessage(
                        content="(resultado anterior removido)",
                        tool_call_id=chamada["id"],
                    )
                )

    return resultado


def _prompt_agente(state) -> list:
    """Prompt dinâmico: system prompt fixo + histórico podado.

    Um prompt estável no prefixo (system + tools) e histórico curto mantêm o
    cache implícito do Gemini valendo entre chamadas.
    """
    if isinstance(state, dict):
        mensagens = state.get("messages", [])
    else:
        mensagens = getattr(state, "messages", [])

    return [SystemMessage(content=_SYSTEM_PROMPT)] + _podar_para_modelo(mensagens or [])


def _configurar_langsmith() -> None:
    if LANGSMITH_API_KEY:
        os.environ["LANGSMITH_API_KEY"] = LANGSMITH_API_KEY
        os.environ["LANGSMITH_ENDPOINT"] = LANGSMITH_ENDPOINT
        os.environ["LANGSMITH_PROJECT"] = LANGSMITH_PROJECT
        os.environ["LANGSMITH_TRACING"] = LANGSMITH_TRACING
        os.environ["LANGCHAIN_TRACING_V2"] = LANGSMITH_TRACING


def _criar_checkpointer():
    global _agente_conn
    _agente_conn = sqlite3.connect(AGENT_CHECKPOINT_DB, check_same_thread=False)
    return SqliteSaver(_agente_conn)


def _criar_agente():
    _configurar_langsmith()

    llm = ChatGoogleGenerativeAI(
        model=GEMINI_MODEL,
        google_api_key=GEMINI_API_KEY,
        temperature=0,
    )

    return create_react_agent(
        model=llm,
        tools=get_agent_tools(),
        checkpointer=_criar_checkpointer(),
        prompt=_prompt_agente,
    )


_agente = None
_agente_conn: sqlite3.Connection | None = None


def _get_agente():
    global _agente
    if _agente is None:
        _agente = _criar_agente()
    return _agente


def _recriar_agente():
    """Fecha a conexão SQLite existente e recria o agente com checkpointer novo.

    Necessário após limpeza de checkpoint corrompido: a conexão em cache pode
    ainda ter referência ao estado antigo.
    """
    global _agente, _agente_conn
    try:
        if _agente_conn is not None:
            _agente_conn.close()
    except Exception as exc:
        logger.warning("Erro ao fechar conexão SQLite ao recriar agente: %s", exc)
    _agente_conn = None
    _agente = _criar_agente()
    return _agente


def _extrair_texto_da_resposta(resultado: dict) -> str:
    mensagens = resultado.get("messages", [])
    if not mensagens:
        return "Não foi possível gerar uma resposta."

    ultima = mensagens[-1]
    conteudo = getattr(ultima, "content", "")

    if isinstance(conteudo, str):
        return conteudo

    if isinstance(conteudo, list):
        partes = []
        for item in conteudo:
            if isinstance(item, dict) and item.get("type") == "text":
                partes.append(item.get("text", ""))
            elif isinstance(item, str):
                partes.append(item)
        return "\n".join(p for p in partes if p).strip() or "Resposta vazia."

    return str(conteudo)


def _historico_corrompido(exc: Exception) -> bool:
    """Retorna True quando o erro indica histórico de conversa inválido.

    O Gemini levanta ChatGoogleGenerativeAIError (não ValueError) quando recebe
    uma sequência de mensagens com tool_calls sem a ToolMessage correspondente.
    O LangGraph levanta ValueError com INVALID_CHAT_HISTORY no mesmo cenário.
    Ambos devem acionar limpeza do checkpoint e retry limpo.
    """
    mensagem = str(exc)
    sinais = (
        "INVALID_CHAT_HISTORY",
        "ToolMessage",
        "function call turn",          # Gemini: tool call sem resposta
        "INVALID_ARGUMENT",            # Gemini: argumento inválido na sequência
        "function response turn",      # Gemini: variante da mesma mensagem
    )
    return any(sinal in mensagem for sinal in sinais)


def _limpar_checkpoint_thread(thread_id: str) -> None:
    """Remove todo o histórico de um thread do SQLite de checkpoints.

    Compatível com qualquer versão do LangGraph — verifica quais tabelas
    existem antes de deletar para não falhar em schemas diferentes.
    """
    conn = None
    try:
        conn = sqlite3.connect(AGENT_CHECKPOINT_DB, check_same_thread=False)
        tabelas_existentes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        for tabela in ("checkpoints", "checkpoint_writes", "checkpoint_blobs"):
            if tabela in tabelas_existentes:
                conn.execute(
                    f"DELETE FROM {tabela} WHERE thread_id = ?", (thread_id,)
                )
        conn.commit()
        logger.info("Checkpoint do thread %s removido.", thread_id)
    except Exception as exc:
        logger.warning("Erro ao limpar checkpoint do thread %s: %s", thread_id, exc)
    finally:
        if conn is not None:
            conn.close()


def _compactar_thread(agente, thread_id: str) -> None:
    """Mantém no checkpoint apenas a janela recente de mensagens.

    Sem isso o SQLite de checkpoints cresce sem limite e o estado inteiro é
    desserializado em cada turno mesmo com o prompt podado.
    """
    try:
        config = {"configurable": {"thread_id": thread_id}}
        estado = agente.get_state(config)
        mensagens = list((estado.values or {}).get("messages", []) or [])
        excedentes = mensagens[: max(0, len(mensagens) - _MENSAGENS_NO_CHECKPOINT)]

        remocoes = [
            RemoveMessage(id=mensagem.id)
            for mensagem in excedentes
            if getattr(mensagem, "id", None)
        ]
        if remocoes:
            agente.update_state(config, {"messages": remocoes})
            logger.info(
                "Thread %s compactado: %d mensagens antigas removidas do checkpoint.",
                thread_id,
                len(remocoes),
            )
    except Exception as exc:
        logger.warning("Erro ao compactar thread %s: %s", thread_id, exc)


class AgenteService:
    """Serviço de orquestração do agente com Gemini e LangSmith."""

    def conversar(self, mensagem: str, thread_id: str) -> dict:
        if not GEMINI_API_KEY:
            raise ValueError("API_KEY_GEMINI não configurada. Verifique o arquivo .env.")

        agente = _get_agente()

        agora_brt = _contexto_datetime_brt()
        mensagem_com_contexto = (
            f"[meu número de whatsapp é {thread_id}] "
            f"[data e hora atual em São Paulo: {agora_brt}] "
            f"{mensagem}"
        )

        try:
            resultado = agente.invoke(
                {"messages": [("human", mensagem_com_contexto)]},
                config={"configurable": {"thread_id": thread_id}},
            )
        except Exception as exc:
            if _historico_corrompido(exc):
                logger.warning(
                    "Histórico corrompido no thread %s — limpando e reiniciando. Erro: %s",
                    thread_id, exc,
                )
                _limpar_checkpoint_thread(thread_id)
                # Recria o agente para forçar nova conexão com o SQLite limpo.
                # O singleton pode ter o checkpointer com conexão em cache.
                agente = _recriar_agente()
                resultado = agente.invoke(
                    {"messages": [("human", mensagem_com_contexto)]},
                    config={"configurable": {"thread_id": thread_id}},
                )
            else:
                raise

        resposta = _extrair_texto_da_resposta(resultado)

        _compactar_thread(agente, thread_id)

        return {
            "thread_id": thread_id,
            "model": GEMINI_MODEL,
            "resposta": resposta,
        }

    @staticmethod
    def verificar_health() -> tuple[dict, int]:
        gemini_api_key_ok = bool(GEMINI_API_KEY)
        gemini_model_ok = bool(GEMINI_MODEL)
        langsmith_enabled = bool(LANGSMITH_API_KEY)

        faltantes = []
        if not gemini_api_key_ok:
            faltantes.append("API_KEY_GEMINI")
        if not gemini_model_ok:
            faltantes.append("GEMINI_MODEL")

        status = "ok" if not faltantes else "error"
        status_code = 200 if status == "ok" else 503

        payload = {
            "status": status,
            "provider": "google-gemini",
            "checks": {
                "gemini_api_key": gemini_api_key_ok,
                "gemini_model": GEMINI_MODEL if gemini_model_ok else None,
                "langsmith_enabled": langsmith_enabled,
            },
        }

        if faltantes:
            payload["missing"] = faltantes

        return payload, status_code

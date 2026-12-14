"""Garante que o histórico enviado ao modelo permaneça pequeno e válido.

O agente já custou ~US$1,80/dia porque reenviava ~500k tokens de histórico
acumulado por chamada. Estas regressões seguram a janela e a integridade do
histórico (ToolMessages sempre respondidas e em ordem).
"""
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from app.service.agente_service import (
    _MENSAGENS_NO_CHECKPOINT,
    _MENSAGENS_NO_MODELO,
    _podar_para_modelo,
    _prompt_agente,
)


def _chamada(tool_call_id: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": "t", "args": {}, "id": tool_call_id}],
        id=f"ai-{tool_call_id}",
    )


def test_janela_limitada_ao_tamanho_configurado():
    mensagens = [HumanMessage(content=f"m{i}", id=str(i)) for i in range(200)]
    resultado = _podar_para_modelo(mensagens)
    assert len(resultado) == _MENSAGENS_NO_MODELO
    assert resultado[-1].content == "m199"
    assert resultado[0].content == f"m{200 - _MENSAGENS_NO_MODELO}"


def test_tool_message_orfa_fora_da_janela_e_descartada():
    mensagens = [HumanMessage(content=f"m{i}", id=str(i)) for i in range(60)]
    mensagens.insert(0, ToolMessage(content="antigo", tool_call_id="t0", name="t"))
    resultado = _podar_para_modelo(mensagens)
    assert all(not isinstance(m, ToolMessage) for m in resultado)


def test_tool_message_fora_de_ordem_e_descartada():
    ai = _chamada("t1")
    tool = ToolMessage(content="x", tool_call_id="t1", name="t")
    resultado = _podar_para_modelo(
        [HumanMessage(content="h", id="h"), tool, ai]
    )
    assert [type(m).__name__ for m in resultado] == [
        "HumanMessage",
        "AIMessage",
        "ToolMessage",
    ]
    assert resultado[-1].tool_call_id == "t1"


def test_tool_message_valida_e_mantida():
    ai = _chamada("t1")
    tool = ToolMessage(content="x", tool_call_id="t1", name="t")
    resultado = _podar_para_modelo(
        [ai, tool, HumanMessage(content="h", id="h2")]
    )
    assert sum(isinstance(m, ToolMessage) for m in resultado) == 1


def test_ai_terminal_com_tool_call_recebe_resposta_vazia():
    ai = _chamada("t9")
    resultado = _podar_para_modelo([HumanMessage(content="h", id="h"), ai])
    assert isinstance(resultado[-1], ToolMessage)
    assert resultado[-1].tool_call_id == "t9"


def test_prompt_agente_prefixo_system_e_janela():
    mensagens = [HumanMessage(content=f"m{i}", id=str(i)) for i in range(80)]
    prompt = _prompt_agente({"messages": mensagens})
    assert isinstance(prompt[0], SystemMessage)
    assert len(prompt) == 1 + _MENSAGENS_NO_MODELO


def test_prompt_agente_sem_historico():
    prompt = _prompt_agente({"messages": []})
    assert len(prompt) == 1
    assert isinstance(prompt[0], SystemMessage)


def test_limites_da_janela_sao_enxutos():
    assert _MENSAGENS_NO_MODELO <= 30
    assert _MENSAGENS_NO_CHECKPOINT <= 60

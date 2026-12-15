"""
Retorna um resumo do treino de um dia: exercícios feitos, pendentes e totais.
Útil para "o que fiz", "o que falta", "resumo do treino", inclusive de dias anteriores.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from langchain_core.tools import tool

from app.core.database import SessionLocal
from app.service.ciclo_service import CicloService
from app.service.execucao_service import ExecucaoService
from app.service.exercicio_service import ExercicioService
from app.service.treino_exercicio import TreinoExercicioService
from app.service.treino_service import TreinoService

_DIAS_SEMANA = [
    "Segunda-feira", "Terca-feira", "Quarta-feira", "Quinta-feira",
    "Sexta-feira", "Sabado", "Domingo",
]

_BRT = timezone(timedelta(hours=-3))


def _dia_pt(dt: datetime) -> str:
    return _DIAS_SEMANA[dt.weekday()]


@tool
def resumo_treino(usuario_id: str, data_iso: str | None = None) -> dict:
    """Retorna o resumo do treino de um dia: exercícios concluídos e pendentes.

    Prioriza o ciclo ativo — usa o treino da sessão em execução no ciclo.
    Se não houver ciclo ativo, usa o treino do dia da semana.
    Se data_iso não for informada, usa o dia atual.

    Use quando o usuário disser:
    - "o que já fiz hoje"
    - "o que falta"
    - "resumo do treino"
    - "fiz tudo hoje?"
    - "terminou o treino"
    - "o que faltou ontem"
    """
    session = SessionLocal()
    try:
        ciclo_service = CicloService(session)
        treino_service = TreinoService(session)
        te_service = TreinoExercicioService(session)
        ex_service = ExercicioService(session)
        execucao_service = ExecucaoService(session)

        # Determina data de referência
        if data_iso:
            try:
                data_ref = datetime.fromisoformat(data_iso).replace(tzinfo=_BRT)
            except ValueError:
                return {"error": f"Data inválida: {data_iso}. Use formato YYYY-MM-DD."}
        else:
            data_ref = datetime.now(_BRT)

        # Tenta usar o ciclo ativo para saber qual treino é o do dia
        treino_id = None
        treino_nome = None
        fonte = "dia_semana"

        try:
            resultado_ciclo = ciclo_service.obter_treino_do_dia(usuario_id)
            if resultado_ciclo.get("fonte") == "ciclo":
                treino_ciclo = resultado_ciclo.get("treino") or {}
                treino_id = treino_ciclo.get("id")
                treino_nome = treino_ciclo.get("nome")
                fonte = "ciclo"
        except Exception:
            pass

        # Fallback: busca pelo dia da semana
        if not treino_id:
            import unicodedata

            def norm(t: str) -> str:
                return "".join(
                    c for c in unicodedata.normalize("NFD", t)
                    if unicodedata.category(c) != "Mn"
                ).strip().lower()

            dia_ref = _dia_pt(data_ref)
            treinos = treino_service.listar_treinos_por_usuario(usuario_id)
            treino_obj = next(
                (
                    t for t in treinos
                    if t.status == "ativo"
                    and t.dia_da_semana
                    and norm(t.dia_da_semana) == norm(dia_ref)
                ),
                None,
            )
            if not treino_obj:
                return {
                    "message": (
                        f"Nenhum treino encontrado para hoje "
                        f"({data_ref.strftime('%d/%m/%Y')})."
                    )
                }
            treino_id = treino_obj.id
            treino_nome = treino_obj.nome

        relacoes = te_service.listar_treinos_exercicios_por_treino(treino_id)

        # Execuções do dia de referência (janela 00:00–23:59 BRT)
        inicio_dia = data_ref.replace(hour=0, minute=0, second=0, microsecond=0)
        fim_dia = data_ref.replace(hour=23, minute=59, second=59, microsecond=999999)

        todas_exec = execucao_service.listar_execucoes_por_usuario(usuario_id)
        exec_dia = {
            e.treino_exercicio_id
            for e in todas_exec
            if inicio_dia <= (
                e.data_execucao.replace(tzinfo=timezone.utc)
                if e.data_execucao.tzinfo is None
                else e.data_execucao
            ).astimezone(_BRT) <= fim_dia
        }

        feitos: list[str] = []
        pendentes: list[dict] = []

        for rel in relacoes:
            try:
                ex = ex_service.obter_exercicio_por_id(rel.exercicio_id)
                nome = ex.nome if ex else rel.exercicio_id
            except ValueError:
                nome = rel.exercicio_id

            if rel.id in exec_dia:
                feitos.append(nome)
            else:
                pendentes.append({"treino_exercicio_id": rel.id, "nome": nome})

        total = len(relacoes)
        pct = round(len(feitos) / total * 100) if total else 0

        return {
            "fonte": fonte,
            "treino": treino_nome,
            "data": data_ref.strftime("%d/%m/%Y"),
            "total_exercicios": total,
            "concluidos": len(feitos),
            "pendentes_count": len(pendentes),
            "percentual": pct,
            "feitos": feitos,
            "pendentes": pendentes,
            "treino_completo": len(pendentes) == 0,
        }

    except Exception as e:
        return {"error": str(e)}
    finally:
        session.close()

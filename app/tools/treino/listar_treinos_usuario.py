from langchain_core.tools import tool

from app.core.database import SessionLocal
from app.service.treino_service import TreinoService
from app.service.treino_exercicio import TreinoExercicioService


@tool
def listar_treinos_usuario(usuario_id: str) -> dict:
    """Lista os treinos ativos de um usuário (resumo: nome, dia e total de exercícios).

    Use quando o usuário perguntar:
    - "quais são meus treinos?"
    - "me mostra o treino de segunda"
    - "tenho treino hoje?"
    - "quero ver todos os meus treinos"

    Para os exercícios de um treino específico, chame obter_exercicios_treino(treino_id).
    """
    session = SessionLocal()
    try:
        treino_service = TreinoService(session)
        te_service = TreinoExercicioService(session)

        todos = treino_service.listar_treinos_por_usuario(usuario_id)
        ativos = [t for t in todos if t.status == "ativo"]

        if not ativos:
            return {"message": "Nenhum treino ativo encontrado."}

        resultado = []
        for treino in ativos:
            total_exercicios = len(
                te_service.listar_treinos_exercicios_por_treino(treino.id)
            )
            resultado.append(
                {
                    "id": treino.id,
                    "nome": treino.nome,
                    "dia_da_semana": treino.dia_da_semana,
                    "total_exercicios": total_exercicios,
                }
            )

        return {"count": len(resultado), "treinos": resultado}

    except ValueError as e:
        return {"error": str(e)}
    finally:
        session.close()

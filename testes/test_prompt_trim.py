"""Garante que o histórico enviado ao modelo permaneça pequeno e válido.

O agente já custou ~US$1,80/dia porque reenviava ~500k tokens de histórico
acumulado por chamada. Estas regressões seguram a janela via pre_model_hook,
que é o ponto correto de interceptação no LangGraph — não quebra o loop ReAct.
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
    _pre_model_hook,
)


def test_janela_limitada_ao_tamanho_configurado():
    mensagens = [HumanMessage(content=f"m{i}", id=str(i)) for i in range(200)]
    resultado = _podar_para_modelo(mensagens)
    assert len(resultado) == _MENSAGENS_NO_MODELO
    assert resultado[-1].content == "m199"
    assert resultado[0].content == f"m{200 - _MENSAGENS_NO_MODELO}"


def test_historico_vazio_retorna_lista_vazia():
    assert _podar_para_modelo([]) == []


def test_pre_model_hook_adiciona_system_prompt():
    msgs = [HumanMessage(content="oi", id="h1")]
    result = _pre_model_hook({"messages": msgs})
    assert "llm_input_messages" in result
    assert isinstance(result["llm_input_messages"][0], SystemMessage)
    assert result["llm_input_messages"][1].content == "oi"


def test_pre_model_hook_poda_historico_longo():
    msgs = [HumanMessage(content=f"m{i}", id=str(i)) for i in range(200)]
    result = _pre_model_hook({"messages": msgs})
    llm_msgs = result["llm_input_messages"]
    # system + janela
    assert len(llm_msgs) == 1 + _MENSAGENS_NO_MODELO
    assert isinstance(llm_msgs[0], SystemMessage)


def test_pre_model_hook_sequencia_valida_preservada():
    """Sequência válida com tool_calls respondidas deve chegar intacta ao modelo."""
    ai = AIMessage(content="", tool_calls=[{"name": "t", "args": {}, "id": "t1"}], id="a1")
    tool = ToolMessage(content="resultado", tool_call_id="t1", name="t")
    result = _pre_model_hook({"messages": [HumanMessage(content="h", id="h1"), ai, tool]})
    llm_msgs = result["llm_input_messages"]
    types = [type(m).__name__ for m in llm_msgs]
    assert types == ["SystemMessage", "HumanMessage", "AIMessage", "ToolMessage"]


def test_pre_model_hook_sem_mensagens():
    result = _pre_model_hook({"messages": []})
    llm_msgs = result["llm_input_messages"]
    assert len(llm_msgs) == 1
    assert isinstance(llm_msgs[0], SystemMessage)


def test_limites_da_janela_sao_enxutos():
    assert _MENSAGENS_NO_MODELO <= 30
    assert _MENSAGENS_NO_CHECKPOINT <= 60

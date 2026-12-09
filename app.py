"""Fase 4: ferramenta web (Streamlit) para o grafo de tecnologias.

Rodar localmente:  streamlit run app.py
"""

import os

import requests
import streamlit as st

from montar_grafo import analisar, gerar_html
from montar_grafo_dados import ChaveAusente, processar


SEGREDOS = ("ANTHROPIC_API_KEY", "OPENALEX_EMAIL")


def carregar_segredos():
    """No deploy, os valores vêm de st.secrets; localmente, do .env.

    Cada secret existente é copiado para o ambiente, que é onde o pipeline
    procura. Sem secrets (uso local), não faz nada e o pipeline lê o .env.
    """
    for nome in SEGREDOS:
        try:
            valor = st.secrets[nome]
        except Exception:  # sem arquivo de secrets ou sem esse item
            continue
        os.environ[nome] = str(valor)


st.set_page_config(page_title="Grafo de tecnologias", layout="wide")
carregar_segredos()

st.title("Grafo de tecnologias a partir da literatura acadêmica")
st.markdown(
    "Busca os artigos mais citados de um tema no **OpenAlex**, usa o **Claude** "
    "para extrair tecnologias, drivers, impactos e players de cada resumo, e "
    "monta um grafo interativo das relações entre eles. O tamanho do nó indica "
    "as citações somadas; a cor, o tipo de entidade."
)

col_tema, col_n = st.columns([3, 1])
tema = col_tema.text_input("Tema", value="carbon capture oil and gas")
MAX_PAPERS = 50  # app público sem senha: limita o custo por geração
n_papers = col_n.number_input("Nº de papers", min_value=5, max_value=MAX_PAPERS,
                              value=40, step=5,
                              help=f"Máximo de {MAX_PAPERS} papers por geração.")
st.caption("Papers já processados ficam em cache e não são cobrados de novo.")

if st.button("Gerar grafo", type="primary", disabled=not tema.strip()):
    barra = st.progress(0.0, text="Buscando papers no OpenAlex...")

    def ao_progredir(i, total, paper, info):
        origem = {"cache": "cache", "api": "Claude"}.get(info, "erro")
        barra.progress(i / total,
                       text=f"Paper {i} de {total} ({origem}): {paper['titulo'][:80]}")

    try:
        n = min(int(n_papers), MAX_PAPERS)  # garante o teto também no servidor
        dados, est = processar(tema.strip(), n, ao_progredir)
    except requests.RequestException as erro:
        st.error(f"Erro ao consultar o OpenAlex: {erro}")
        st.stop()
    except ChaveAusente as erro:
        st.error(str(erro))
        st.stop()
    barra.empty()

    analise = analisar(dados)
    if analise is None:
        st.warning("Nenhuma entidade encontrada para esse tema.")
        st.stop()
    st.session_state["resultado"] = {
        "tema": tema.strip(),
        "est": est,
        "analise": analise,
        "html": gerar_html(analise["grafo_limpo"]),
        "falhas": dados["falhas"],
    }

# Mostra o último resultado (fica guardado entre interações na página)
res = st.session_state.get("resultado")
if res:
    est, a = res["est"], res["analise"]
    st.success(
        f"Tema: **{res['tema']}** · {est['n_papers']} papers "
        f"({est['n_cache']} do cache, {est['n_falhas']} falhas) · "
        f"custo estimado desta execução: **US$ {est['custo']:.4f}** "
        f"({est['tokens_entrada']:,} + {est['tokens_saida']:,} tokens)"
    )

    # Nomes no HTML vêm do LLM, mas gerar_html() já remove < e > deles.
    st.iframe(res["html"], height=620)

    st.subheader("Análise")
    g, g_limpo = a["grafo"], a["grafo_limpo"]
    c1, c2, c3 = st.columns(3)
    c1.metric("Nós no grafo", g_limpo.number_of_nodes(),
              help=f"{g.number_of_nodes()} antes da limpeza")
    c2.metric("Arestas", g_limpo.number_of_edges(),
              help=f"{g.number_of_edges()} antes da limpeza")
    c3.metric("Removidos na limpeza", g.number_of_nodes() - g_limpo.number_of_nodes(),
              help="Nós fora do maior componente conectado")

    st.markdown("**5 entidades mais centrais** (grau = nº de conexões)")
    st.dataframe(
        [{"Entidade": t["nome"], "Tipo": t["tipo"], "Conexões": t["conexoes"],
          "Citações somadas": t["citacoes"]} for t in a["top"]],
        hide_index=True, width="stretch",
    )

    if res["falhas"]:
        with st.expander(f"{len(res['falhas'])} paper(s) com erro na extração"):
            for f in res["falhas"]:
                st.write(f"- {f['paper']}: {f['erro']}")

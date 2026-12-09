"""Fase 3: monta o grafo a partir de dados_grafo.json e gera grafo.html (pyvis)."""

import json
import math
import sys

import networkx as nx
from pyvis.network import Network

ARQUIVO_DADOS = "dados_grafo.json"
ARQUIVO_HTML = "grafo.html"

CORES = {
    "Tecnologia": "#2a78d6",
    "Driver": "#e0892b",
    "Impacto": "#3a9b5c",
    "Player": "#9b59b6",
}
TAMANHO_MIN, TAMANHO_MAX = 10, 60


def construir_grafo(dados):
    """Nós = entidades; arestas = relações (com direção e rótulo)."""
    g = nx.MultiDiGraph()  # "Multi": aceita 2+ relações entre o mesmo par
    for e in dados["entidades"]:
        g.add_node(e["id"], nome=e["nome"], tipo=e["tipo"],
                   n_papers=e["n_papers"], citacoes=e["soma_citacoes"])
    for r in dados["relacoes"]:
        g.add_edge(r["origem"], r["destino"], rotulo=r["rotulo"],
                   n_papers=r["n_papers"])
    return g


def maior_componente(g):
    """Mantém só o maior grupo de nós ligados entre si (ignorando a direção)."""
    componentes = list(nx.weakly_connected_components(g))
    maior = max(componentes, key=len)
    return g.subgraph(maior).copy(), len(componentes)


def tamanho_no(citacoes, minimo, maximo):
    """Escala pela raiz quadrada: evita que o nó mais citado esmague os outros."""
    if maximo == minimo:
        return (TAMANHO_MIN + TAMANHO_MAX) / 2
    t = (math.sqrt(citacoes) - math.sqrt(minimo)) / (math.sqrt(maximo) - math.sqrt(minimo))
    return TAMANHO_MIN + t * (TAMANHO_MAX - TAMANHO_MIN)


def legenda_html():
    itens = "".join(
        f'<div style="margin:3px 0"><span style="display:inline-block;width:12px;'
        f'height:12px;border-radius:50%;background:{cor};margin-right:6px;'
        f'vertical-align:middle"></span>{tipo}</div>'
        for tipo, cor in CORES.items()
    )
    return (
        '<div style="position:fixed;top:16px;left:16px;background:white;'
        'border:1px solid #ccc;border-radius:6px;padding:10px 14px;'
        'font:13px sans-serif;z-index:10;box-shadow:0 1px 4px rgba(0,0,0,.15)">'
        '<b>Tipo de entidade</b>' + itens +
        '<div style="margin-top:6px;color:#666;font-size:11px">'
        'Tamanho = citações somadas</div></div>'
    )


def texto_seguro(s):
    """Os nomes vêm do LLM/resumos: tira < e > para não virarem HTML/script."""
    return str(s).replace("<", "‹").replace(">", "›")


def gerar_html(g):
    net = Network(height="96vh", width="100%", directed=True,
                  cdn_resources="in_line",  # embute o JS: abre offline
                  bgcolor="#ffffff")
    citacoes = [d["citacoes"] for _, d in g.nodes(data=True)]
    cmin, cmax = min(citacoes), max(citacoes)

    for no, d in g.nodes(data=True):
        net.add_node(
            no,
            label=texto_seguro(d["nome"]),
            color=CORES.get(d["tipo"], "#999999"),
            size=tamanho_no(d["citacoes"], cmin, cmax),
            font={"size": 28},  # grande o bastante para aparecer na visão geral
            title=(f"{texto_seguro(d['nome'])}\nTipo: {d['tipo']}\n"
                   f"Citações somadas: {d['citacoes']:,}\n"
                   f"Papers: {d['n_papers']}"),
        )
    for origem, destino, d in g.edges(data=True):
        net.add_edge(origem, destino, label=d["rotulo"],
                     title=f"{d['rotulo']} ({d['n_papers']} paper(s))",
                     color="#b0b0b0", font={"size": 16, "color": "#777"})

    net.barnes_hut(gravity=-6000, spring_length=160)  # física: espalha os nós
    # Por padrão o vis.js esconde rótulos com menos de 5px na tela; com 3px
    # os nomes continuam visíveis em janelas menores (ex.: embutido no app).
    net.options.nodes = {"scaling": {"label": {"drawThreshold": 3}}}
    html = net.generate_html()
    return html.replace("<body>", "<body>" + legenda_html(), 1)


def analisar(dados, n_top=5):
    """Monta o grafo, limpa (maior componente) e calcula os mais centrais.

    Retorna um dicionário com os grafos, contagens e o top por grau,
    ou None se não houver nenhuma entidade.
    """
    g = construir_grafo(dados)
    if g.number_of_nodes() == 0:
        return None
    g_limpo, n_comp = maior_componente(g)
    graus = sorted(g_limpo.degree(), key=lambda x: x[1], reverse=True)
    top = [{"nome": g_limpo.nodes[no]["nome"],
            "tipo": g_limpo.nodes[no]["tipo"],
            "conexoes": grau,
            "citacoes": g_limpo.nodes[no]["citacoes"]}
           for no, grau in graus[:n_top]]
    return {"grafo": g, "grafo_limpo": g_limpo, "n_componentes": n_comp,
            "top": top}


def main():
    try:
        with open(ARQUIVO_DADOS, encoding="utf-8") as f:
            dados = json.load(f)
    except FileNotFoundError:
        sys.exit(f"{ARQUIVO_DADOS} não encontrado: rode antes montar_grafo_dados.py.")

    a = analisar(dados)
    if a is None:
        sys.exit("Nenhuma entidade nos dados.")
    g, g_limpo = a["grafo"], a["grafo_limpo"]
    print(f"Grafo completo: {g.number_of_nodes()} nós, {g.number_of_edges()} arestas")
    print(f"Componentes encontrados: {a['n_componentes']}")
    print(f"Após limpeza (maior componente): {g_limpo.number_of_nodes()} nós, "
          f"{g_limpo.number_of_edges()} arestas")
    print(f"Removidos: {g.number_of_nodes() - g_limpo.number_of_nodes()} nós, "
          f"{g.number_of_edges() - g_limpo.number_of_edges()} arestas")

    print("\nTop 5 entidades mais centrais (grau = nº de conexões):")
    for t in a["top"]:
        print(f"  - {t['nome']} [{t['tipo']}]: {t['conexoes']} conexões, "
              f"{t['citacoes']:,} citações")

    with open(ARQUIVO_HTML, "w", encoding="utf-8") as f:
        f.write(gerar_html(g_limpo))
    print(f"\nVisualização salva em {ARQUIVO_HTML}")


if __name__ == "__main__":
    main()

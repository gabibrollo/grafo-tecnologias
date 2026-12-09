"""Teste de conexão com o OpenAlex: busca os papers mais citados de um tema."""

import textwrap

import requests

# ---- Configuração (troque à vontade) ----
TEMA = "carbon capture oil and gas"
EMAIL = "gabriela.brollo@bip-group.com"  # e-mail do polite pool
QUANTIDADE = 5

URL = "https://api.openalex.org/works"


def reconstruir_resumo(indice_invertido):
    """Transforma {"palavra": [posições]} de volta em texto corrido."""
    if not indice_invertido:
        return None
    pares = []
    for palavra, posicoes in indice_invertido.items():
        for pos in posicoes:
            pares.append((pos, palavra))
    pares.sort()  # ordena pela posição
    return " ".join(palavra for _, palavra in pares)


def buscar_papers(tema, quantidade):
    parametros = {
        # Busca só no título e no resumo (não no texto completo),
        # para evitar papers que citam as palavras apenas de passagem.
        "filter": f"title_and_abstract.search:{tema}",
        "sort": "cited_by_count:desc",
        "per_page": quantidade,
        "mailto": EMAIL,
    }
    resposta = requests.get(URL, params=parametros, timeout=30)
    resposta.raise_for_status()  # gera erro se o status HTTP não for 2xx
    return resposta.json().get("results", [])


def main():
    print(f'Buscando os {QUANTIDADE} papers mais citados sobre: "{TEMA}"\n')

    try:
        papers = buscar_papers(TEMA, QUANTIDADE)
    except requests.RequestException as erro:
        print(f"Erro ao consultar o OpenAlex: {erro}")
        return

    if not papers:
        print("Nenhum resultado encontrado para esse tema.")
        return

    for i, paper in enumerate(papers, start=1):
        titulo = paper.get("title") or "(sem título)"
        ano = paper.get("publication_year") or "?"
        citacoes = paper.get("cited_by_count", 0)
        resumo = reconstruir_resumo(paper.get("abstract_inverted_index"))

        print(f"[{i}] {titulo}")
        print(f"    Ano: {ano} | Citações: {citacoes}")
        if resumo:
            trecho = textwrap.shorten(resumo, width=220, placeholder=" ...")
            print(textwrap.fill(trecho, width=110,
                                initial_indent="    Resumo: ",
                                subsequent_indent="            "))
        else:
            print("    Resumo: (não disponível)")
        print()


if __name__ == "__main__":
    main()

"""Fase 2: extrai entidades e relações dos resumos com o Claude e agrega os dados.

Fluxo: OpenAlex (papers) -> Claude (entidades/relações em JSON) -> agregação
-> dados_grafo.json
"""

import json
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict

import anthropic
import requests
from dotenv import load_dotenv

from buscar_papers import buscar_papers, reconstruir_resumo

# ---- Configuração (troque à vontade) ----
TEMA = "carbon capture oil and gas"
N_PAPERS = 30
MODELO = "claude-sonnet-5-5"
ARQUIVO_SAIDA = "dados_grafo.json"
ARQUIVO_CACHE = "extracoes_brutas.json"  # respostas do Claude por paper

# Mapa de sinônimos (editável). Cada trecho à esquerda é trocado pelo da
# direita DENTRO do nome; a fusão só acontece se o nome inteiro ficar igual.
# Ex.: "CO2 emissions" -> "carbon dioxide emission", mas
#      "CO2 emissions reduction" continua diferente (tem "reduction" a mais).
SINONIMOS = {
    "co2": "carbon dioxide",
    # "carbon" nesses termos quase sempre significa CO2 (carbon capture,
    # carbon emissions...). A 2ª linha protege "carbon dioxide" de virar
    # "carbon dioxide dioxide": o trecho mais longo é testado primeiro.
    "carbon": "carbon dioxide",
    "carbon dioxide": "carbon dioxide",
    "ghg": "greenhouse gas",
    "ccs": "carbon capture and storage",
    "ccu": "carbon capture and utilization",
    "ccus": "carbon capture utilization and storage",
    "carbon capture storage utilization": "carbon capture utilization and storage",
    "utilisation": "utilization",
    "mof": "metal organic framework",
    "eor": "enhanced oil recovery",
}
PALAVRAS_LIGACAO = {"and", "of", "the", "a", "an"}
PLURAIS_IRREGULARES = {"gases": "gas", "biomasses": "biomass"}

# Preço do Claude Sonnet 5.5 (US$ por 1 milhão de tokens)
PRECO_ENTRADA = 2.00
PRECO_SAIDA = 10.00

TIPOS = ["Tecnologia", "Driver", "Impacto", "Player"]
ROTULOS = ["habilita", "depende de", "reduz", "acelera", "exige",
           "compete com", "investe em"]

# Esquema JSON que a resposta do Claude é obrigada a seguir.
# Os "enum" garantem que só apareçam os tipos e rótulos permitidos.
ESQUEMA = {
    "type": "object",
    "properties": {
        "entidades": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "nome": {"type": "string"},
                    "tipo": {"type": "string", "enum": TIPOS},
                },
                "required": ["nome", "tipo"],
                "additionalProperties": False,
            },
        },
        "relacoes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "origem": {"type": "string"},
                    "destino": {"type": "string"},
                    "rotulo": {"type": "string", "enum": ROTULOS},
                },
                "required": ["origem", "destino", "rotulo"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["entidades", "relacoes"],
    "additionalProperties": False,
}

INSTRUCOES = f"""Você extrai um grafo de conhecimento de resumos de artigos científicos.

Tipos de entidade permitidos:
- Tecnologia: técnica, processo, material ou equipamento (ex.: "amine scrubbing").
- Driver: força que motiva a adoção (regulação, preço de carbono, meta climática...).
- Impacto: efeito ou resultado (redução de emissões, custo, eficiência...).
- Player: organização, empresa, país ou instituição.

Rótulos de relação permitidos: {", ".join(ROTULOS)}.

Regras:
1. Use somente entidades mencionadas explicitamente no resumo. Não invente nada.
2. Use o nome como aparece no resumo, em inglês, na forma mais curta e canônica
   (ex.: "carbon capture and storage", sem siglas entre parênteses).
3. Só crie uma relação se o resumo a afirmar claramente. Se não houver, deixe a
   lista de relações vazia: não force relações.
4. "origem" e "destino" devem ser nomes que estão na sua lista de entidades.
"""


# ---------------- Normalização de nomes ----------------

def singular(p):
    """Plural -> singular para palavras em inglês (regras simples)."""
    if p in PLURAIS_IRREGULARES:
        return PLURAIS_IRREGULARES[p]
    if len(p) <= 3 or not p.endswith("s") or p.endswith(("ss", "us", "is")):
        return p                                  # "ccs", "process", "ccus", "analysis"
    if p.endswith("ies"):
        return p[:-3] + "y"                       # technologies -> technology
    if p.endswith(("sses", "xes", "ches", "shes")):
        return p[:-2]                             # processes -> process
    return p[:-1]                                 # emissions -> emission


def palavras_limpas(texto):
    """Minúsculas, sem acento/pontuação/parênteses/ligação, tudo no singular."""
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    texto = texto.lower()
    texto = re.sub(r"\(.*?\)", " ", texto)        # remove siglas entre parênteses
    texto = texto.replace("&", " and ").replace("co 2", "co2")
    texto = re.sub(r"[^a-z0-9 ]", " ", texto)     # tira pontuação e hífens
    return [singular(p) for p in texto.split() if p not in PALAVRAS_LIGACAO]


# Sinônimos já limpos, do trecho mais longo para o mais curto.
_SINONIMOS = sorted(
    ((tuple(palavras_limpas(k)), palavras_limpas(v)) for k, v in SINONIMOS.items()),
    key=lambda par: len(par[0]), reverse=True,
)


def aplicar_sinonimos(palavras):
    """Troca trechos do mapa de sinônimos; repete até não mudar mais."""
    for _ in range(5):
        saida, i = [], 0
        while i < len(palavras):
            for chave, valor in _SINONIMOS:
                if tuple(palavras[i:i + len(chave)]) == chave:
                    saida.extend(valor)
                    i += len(chave)
                    break
            else:
                saida.append(palavras[i])
                i += 1
        if saida == palavras:
            break
        palavras = saida
    return palavras


def normalizar(nome):
    """Chave de fusão: 'CO2 Emissions' == 'carbon dioxide emission'."""
    return " ".join(aplicar_sinonimos(palavras_limpas(nome)))


# ---------------- Etapas ----------------

def obter_papers(tema, n):
    """Busca papers no OpenAlex e fica com os n primeiros que têm resumo."""
    brutos = buscar_papers(tema, n * 2)  # pede a mais: alguns vêm sem resumo
    papers = []
    for p in brutos:
        resumo = reconstruir_resumo(p.get("abstract_inverted_index"))
        if resumo:
            papers.append({
                "id": p.get("id"),
                "titulo": p.get("title") or "(sem título)",
                "ano": p.get("publication_year"),
                "citacoes": p.get("cited_by_count", 0),
                "resumo": resumo,
            })
        if len(papers) == n:
            break
    return papers


def extrair(cliente, paper):
    """Chama o Claude para um resumo. Retorna (dados, tokens_entrada, tokens_saida)."""
    resposta = cliente.beta.messages.create(
        model=MODELO,
        max_tokens=16000,
        output_config={
            "effort": "medium",
            "format": {"type": "json_schema", "schema": ESQUEMA},
        },
        # Se o modelo recusar por política, a API tenta um modelo alternativo.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=INSTRUCOES,
        messages=[{
            "role": "user",
            "content": f"Título: {paper['titulo']}\n\nResumo: {paper['resumo']}",
        }],
    )
    uso = resposta.usage
    if resposta.stop_reason == "refusal":
        raise RuntimeError("o modelo recusou este resumo")
    if resposta.stop_reason == "max_tokens":
        raise RuntimeError("resposta cortada (max_tokens)")
    texto = next(b.text for b in resposta.content if b.type == "text")
    return json.loads(texto), uso.input_tokens, uso.output_tokens


def agregar(resultados):
    """Junta entidades/relações de todos os papers num único grafo."""
    entidades = {}  # chave normalizada -> dados agregados
    for paper, dados in resultados:
        vistas_neste_paper = set()
        for e in dados["entidades"]:
            chave = normalizar(e["nome"])
            if not chave:
                continue
            ent = entidades.setdefault(chave, {
                "nomes": Counter(), "tipos": Counter(),
                "papers": set(), "citacoes": 0,
            })
            ent["nomes"][e["nome"].strip()] += 1
            ent["tipos"][e["tipo"]] += 1
            if chave not in vistas_neste_paper:  # conta cada paper uma vez só
                vistas_neste_paper.add(chave)
                ent["papers"].add(paper["id"])
                ent["citacoes"] += paper["citacoes"]

    relacoes = defaultdict(set)  # (origem, destino, rótulo) -> ids dos papers
    for paper, dados in resultados:
        for r in dados["relacoes"]:
            o, d = normalizar(r["origem"]), normalizar(r["destino"])
            if o in entidades and d in entidades and o != d:
                relacoes[(o, d, r["rotulo"])].add(paper["id"])

    lista_ent = [{
        "id": chave,
        "nome": ent["nomes"].most_common(1)[0][0],  # grafia mais frequente
        "tipo": ent["tipos"].most_common(1)[0][0],  # tipo mais frequente
        "n_papers": len(ent["papers"]),
        "soma_citacoes": ent["citacoes"],
        "papers": sorted(ent["papers"]),
    } for chave, ent in entidades.items()]
    lista_ent.sort(key=lambda e: e["soma_citacoes"], reverse=True)

    lista_rel = [{
        "origem": o, "destino": d, "rotulo": rot,
        "n_papers": len(ids), "papers": sorted(ids),
    } for (o, d, rot), ids in relacoes.items()]
    lista_rel.sort(key=lambda r: r["n_papers"], reverse=True)

    return lista_ent, lista_rel


# ---------------- Cache e pipeline ----------------

def carregar_cache():
    """Lê as extrações já feitas: {id_do_paper: {"titulo", "modelo", "extracao"}}."""
    try:
        with open(ARQUIVO_CACHE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def salvar_cache(cache):
    with open(ARQUIVO_CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)


class ChaveAusente(Exception):
    """A chave da API não foi configurada."""


def criar_cliente():
    """Cria o cliente do Claude com a chave do ambiente.

    Localmente a chave vem do .env (load_dotenv); no deploy, o app copia
    st.secrets para o ambiente antes de chamar esta função.
    """
    load_dotenv()  # lê o .env e coloca ANTHROPIC_API_KEY no ambiente
    chave = os.environ.get("ANTHROPIC_API_KEY", "")
    if not chave or chave == "cole_sua_chave_aqui":
        raise ChaveAusente("Configure ANTHROPIC_API_KEY (no .env ou nos secrets).")
    return anthropic.Anthropic()


def custo_estimado(tok_in, tok_out):
    return tok_in / 1e6 * PRECO_ENTRADA + tok_out / 1e6 * PRECO_SAIDA


def processar(tema, n_papers, ao_progredir=None):
    """Pipeline completo: OpenAlex -> Claude (com cache) -> agregação.

    ao_progredir(i, total, paper, info) é chamada a cada paper (opcional);
    info diz se veio do cache, da API ou deu erro.
    Retorna (dados, estatisticas). Pode lançar requests.RequestException
    (OpenAlex fora) ou ChaveAusente (paper fora do cache e sem chave).
    """
    papers = obter_papers(tema, n_papers)
    cache = carregar_cache()
    cliente = None  # só é criado se algum paper não estiver no cache
    resultados, falhas = [], []
    tok_in = tok_out = n_cache = 0

    for i, paper in enumerate(papers, start=1):
        if paper["id"] in cache:
            dados = cache[paper["id"]]["extracao"]
            n_cache += 1
            resultados.append((paper, dados))
            info = "cache"
        else:
            if cliente is None:
                cliente = criar_cliente()
            try:
                dados, t_in, t_out = extrair(cliente, paper)
            except (anthropic.APIError, RuntimeError, json.JSONDecodeError,
                    StopIteration) as erro:
                falhas.append({"paper": paper["titulo"], "erro": str(erro)})
                info = f"erro: {erro}"
            else:
                cache[paper["id"]] = {"titulo": paper["titulo"], "modelo": MODELO,
                                      "extracao": dados}
                salvar_cache(cache)  # grava a cada paper: não perde o que já foi pago
                tok_in += t_in
                tok_out += t_out
                resultados.append((paper, dados))
                info = "api"
        if ao_progredir:
            ao_progredir(i, len(papers), paper, info)

    entidades, relacoes = agregar(resultados)
    dados = {
        "tema": tema,
        "modelo": MODELO,
        "papers": [{k: p[k] for k in ("id", "titulo", "ano", "citacoes")}
                   for p, _ in resultados],
        "entidades": entidades,
        "relacoes": relacoes,
        "falhas": falhas,
    }
    estatisticas = {
        "n_papers": len(papers),
        "n_cache": n_cache,
        "n_falhas": len(falhas),
        "tokens_entrada": tok_in,
        "tokens_saida": tok_out,
        "custo": custo_estimado(tok_in, tok_out),
    }
    return dados, estatisticas


# ---------------- Programa principal (terminal) ----------------

def main():
    def mostrar(i, total, paper, info):
        print(f"Paper {i} de {total}: {paper['titulo'][:70]}  [{info}]")

    print(f'Buscando {N_PAPERS} papers sobre "{TEMA}" no OpenAlex...')
    try:
        dados, est = processar(TEMA, N_PAPERS, mostrar)
    except requests.RequestException as erro:
        sys.exit(f"Erro ao consultar o OpenAlex: {erro}")
    except ChaveAusente as erro:
        sys.exit(str(erro))
    if not dados["papers"]:
        sys.exit("Nenhum paper processado.")

    with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)

    print("\n=========== RESUMO ===========")
    print(f"Papers processados: {len(dados['papers'])} (do cache: {est['n_cache']}, "
          f"falhas: {est['n_falhas']})")
    print(f"Entidades (após juntar iguais): {len(dados['entidades'])}")
    print(f"Relações: {len(dados['relacoes'])}")
    print("\nTop 5 entidades por soma de citações:")
    for e in dados["entidades"][:5]:
        print(f"  - {e['nome']} [{e['tipo']}]: {e['n_papers']} papers, "
              f"{e['soma_citacoes']:,} citações")
    print(f"\nTokens: {est['tokens_entrada']:,} entrada + {est['tokens_saida']:,} saída")
    print(f"Custo estimado: ~US$ {est['custo']:.4f}")
    print(f"Dados salvos em {ARQUIVO_SAIDA}")


if __name__ == "__main__":
    main()

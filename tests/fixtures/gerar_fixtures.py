"""
Gera planilhas sinteticas no formato Shopee (.xlsx) em tests/fixtures/
utilizando apenas coordenadas publicas da malha viaria do Lago Sul e dados ficticios.
"""

import os
import sys

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
VENDOR_DIR = os.path.join(BASE_DIR, "vendor")
if VENDOR_DIR not in sys.path:
    sys.path.insert(0, VENDOR_DIR)

import openpyxl

CABECALHO = [
    "AT ID",
    "Sequence",
    "Stop",
    "SPX TN",
    "Destination Address",
    "Bairro",
    "City",
    "Zipcode/Postal code",
    "Latitude",
    "Longitude",
]


def _salvar_planilha(nome_arquivo: str, linhas: list):
    caminho = os.path.join(os.path.dirname(__file__), nome_arquivo)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Route"
    ws.append(CABECALHO)
    for linha in linhas:
        ws.append(linha)
    wb.save(caminho)
    wb.close()
    return caminho


def gerar_todas():
    # 1. rota_padrao.xlsx (16 pacotes, 12 paradas: 4 comercios, 8 residencias)
    linhas_padrao = [
        ["AT20260101TEST1", 1, 1, "BR000000000001A", "Quadra SHIS QI 9 Bloco A, 10, Loja Modelo", "Lago Sul", "Brasília", "71625-000", -15.830490, -47.876490],
        ["AT20260101TEST1", 2, 1, "BR000000000002A", "Quadra SHIS QI 9 Bloco A, 10, Loja Modelo", "Lago Sul", "Brasília", "71625-000", -15.830490, -47.876490],
        ["AT20260101TEST1", 3, 2, "BR000000000003A", "Comércio Local SHIS QI 13 Bloco B, Sala 102", "Lago Sul", "Brasília", "71635-000", -15.843435, -47.877125],
        ["AT20260101TEST1", 4, 3, "BR000000000004A", "Área Especial SHIS QI 15 Lote A, Centro Médico Modelo", "Lago Sul", "Brasília", "71635-200", -15.846840, -47.880325],
        ["AT20260101TEST1", 5, 4, "BR000000000005A", "Quadra SHIS QI 11 Bloco C, 20, Drogaria Exemplo", "Lago Sul", "Brasília", "71625-200", -15.835717, -47.871084],
        ["AT20260101TEST1", 6, 5, "BR000000000006A", "SHIS QI 9 Conjunto 13, Casa 10", "Lago Sul", "Brasília", "71625-130", -15.834746, -47.875643],
        ["AT20260101TEST1", 7, 5, "BR000000000007A", "SHIS QI 9 Conjunto 13, Casa 10", "Lago Sul", "Brasília", "71625-130", -15.834746, -47.875643],
        ["AT20260101TEST1", 8, 6, "BR000000000008A", "SHIS QI 11 Conjunto 3, Casa 10", "Lago Sul", "Brasília", "71625-230", -15.833858, -47.872069],
        ["AT20260101TEST1", 9, 7, "BR000000000009A", "SHIS QI 13 Conjunto 10, Casa 10", "Lago Sul", "Brasília", "71635-100", -15.845945, -47.875671],
        ["AT20260101TEST1", 10, 7, "BR000000000010A", "SHIS QI 13 Conjunto 10, Casa 10", "Lago Sul", "Brasília", "71635-100", -15.845945, -47.875671],
        ["AT20260101TEST1", 11, 8, "BR000000000011A", "SHIS QI 15 Conjunto 4, Casa 10", "Lago Sul", "Brasília", "71635-240", -15.846200, -47.881142],
        ["AT20260101TEST1", 12, 9, "BR000000000012A", "SHIS QL 10 Conjunto 3, Casa 10", "Lago Sul", "Brasília", "71620-230", -15.835204, -47.882924],
        ["AT20260101TEST1", 13, 10, "BR000000000013A", "SHIS QL 22 Conjunto 6, Casa 10", "Lago Sul", "Brasília", "71650-260", -15.841744, -47.847282],
        ["AT20260101TEST1", 14, 11, "BR000000000014A", "SHIS QL 24 Conjunto 5, Casa 10", "Lago Sul", "Brasília", "71655-250", -15.835196, -47.835890],
        ["AT20260101TEST1", None, None, "BR000000000015A", "SHDB QL 32 Conjunto 17 Casa 1, 01", "Lago Sul", "Brasília", "71676-000", -15.802300, -47.811300],
        ["AT20260101TEST1", 16, 12, "BR000000000016A", "SMDB Conjunto 3 Lote 7, Casa 10", "Lago Sul", "Brasília", "71680-030", -15.873578, -47.867998],
    ]
    _salvar_planilha("rota_padrao.xlsx", linhas_padrao)

    # 2. rota_parcial.xlsx e rota_completa.xlsx (mesmo AT ID para testar idempotencia)
    linhas_completa = [
        ["AT20260102TEST2", 1, 1, "BR000000000101A", "Quadra SHIS QI 9 Bloco B, 12, Loja Exemplo", "Lago Sul", "Brasília", "71625-000", -15.830490, -47.876490],
        ["AT20260102TEST2", 2, 2, "BR000000000102A", "Quadra SHIS QI 13 Bloco A, Sala 201", "Lago Sul", "Brasília", "71635-000", -15.843435, -47.877125],
        ["AT20260102TEST2", 3, 3, "BR000000000103A", "SHIS QI 9 Conjunto 13, Casa 20", "Lago Sul", "Brasília", "71625-130", -15.834746, -47.875643],
        ["AT20260102TEST2", 4, 4, "BR000000000104A", "SHIS QI 11 Conjunto 3, Casa 20", "Lago Sul", "Brasília", "71625-230", -15.833858, -47.872069],
        ["AT20260102TEST2", 5, 5, "BR000000000105A", "SHIS QI 13 Conjunto 10, Casa 20", "Lago Sul", "Brasília", "71635-100", -15.845945, -47.875671],
        ["AT20260102TEST2", 6, 6, "BR000000000106A", "SHIS QL 10 Conjunto 3, Casa 20", "Lago Sul", "Brasília", "71620-230", -15.835204, -47.882924],
        ["AT20260102TEST2", 7, 7, "BR000000000107A", "SHIS QL 22 Conjunto 6, Casa 20", "Lago Sul", "Brasília", "71650-260", -15.841744, -47.847282],
        ["AT20260102TEST2", 8, 8, "BR000000000108A", "SHIS QL 24 Conjunto 5, Casa 20", "Lago Sul", "Brasília", "71655-250", -15.835196, -47.835890],
        ["AT20260102TEST2", 9, 9, "BR000000000109A", "SMDB Conjunto 3 Lote 7, Casa 20", "Lago Sul", "Brasília", "71680-030", -15.873578, -47.867998],
        ["AT20260102TEST2", 10, 10, "BR000000000110A", "SHIS QI 15 Conjunto 4, Casa 20", "Lago Sul", "Brasília", "71635-240", -15.846200, -47.881142],
    ]
    _salvar_planilha("rota_parcial.xlsx", linhas_completa[:6])
    _salvar_planilha("rota_completa.xlsx", linhas_completa)

    # 3. rota_anomalias.xlsx (1 outlier fora da area + 1 area militar suspeita)
    linhas_anomalias = [
        ["AT20260103TEST3", 1, 1, "BR000000000201A", "SHIS QI 11 Conjunto 3, Casa 30", "Lago Sul", "Brasília", "71625-230", -15.833858, -47.872069],
        ["AT20260103TEST3", 2, 2, "BR000000000202A", "SHIS QI 15 Conjunto 4, Casa 30", "Lago Sul", "Brasília", "71635-240", -15.846200, -47.881142],
        ["AT20260103TEST3", 3, 3, "BR000000000203A", "Quadra 1 Conjunto A, Casa 10", "Setor Residencial Leste", "Planaltina", "73310-000", -15.618000, -47.654000],
        ["AT20260103TEST3", 4, 4, "BR000000000204A", "Área Militar, Setor Aeronáutico, Lote 1", "Lago Sul", "Brasília", "71600-000", -15.846840, -47.880325],
    ]
    _salvar_planilha("rota_anomalias.xlsx", linhas_anomalias)

    # 4. rota_agrupamento_estrito.xlsx (casos de agrupamento estrito com coords proximas)
    linhas_estrito = [
        ["AT20260104TEST4", 1, 1, "BR000000000301A", "SHDB QL 32 Cj 1 Casa, 10", "Lago Sul", "Brasília", "71676-000", -15.802567, -47.805025],
        ["AT20260104TEST4", 2, 2, "BR000000000302A", "Quadra SHDB QL 32 Conjunto 1, 12", "Lago Sul", "Brasília", "71676-000", -15.802570, -47.805028],
        ["AT20260104TEST4", 3, 3, "BR000000000303A", "Quadra SHDB QL 32 Conjunto 1, 14", "Lago Sul", "Brasília", "71676-000", -15.802573, -47.805031],
        ["AT20260104TEST4", 4, 4, "BR000000000304A", "Quadra SHIS QI 13 Bloco A, 101", "Lago Sul", "Brasília", "71635-000", -15.843435, -47.877125],
        ["AT20260104TEST4", 5, 5, "BR000000000305A", "Quadra SHIS QI 13 Bloco B, 102", "Lago Sul", "Brasília", "71635-000", -15.843435, -47.877125],
        ["AT20260104TEST4", 6, 6, "BR000000000306A", "Quadra SHIS QI 15 Bloco G, 10", "Lago Sul", "Brasília", "71635-200", -15.846840, -47.880325],
        ["AT20260104TEST4", 7, 7, "BR000000000307A", "Quadra SHIS QI 15 Bloco G 1, 1, Centro Médico Modelo", "Lago Sul", "Brasília", "71635-200", -15.846840, -47.880325],
        ["AT20260104TEST4", 8, 8, "BR000000000308A", "SHIS QI 11 Conjunto 3, Casa 5", "Lago Sul", "Brasília", "71625-230", -15.833858, -47.872069],
        ["AT20260104TEST4", 9, 8, "BR000000000309A", "SHIS QI 11 Conjunto 3, Casa 5", "Lago Sul", "Brasília", "71625-230", -15.833858, -47.872069],
    ]
    _salvar_planilha("rota_agrupamento_estrito.xlsx", linhas_estrito)


if __name__ == "__main__":
    gerar_todas()
    print("Fixtures geradas com sucesso em tests/fixtures/")

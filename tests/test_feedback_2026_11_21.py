import unittest
from unittest.mock import patch

from app.comercio import avaliar_endereco
from app.db import descartar_banco_teste, get_db, init_db, set_modo_teste
from app.distancias import (
    calcular_rota_entre_pontos,
    haversine_metros,
    obter_matriz_distancias,
    snap_ao_segmento_mais_proximo,
)
from app.estado import obter_estado_completo
from app.leitor import importar_planilha_para_db
from app.otimizador import otimizar_2opt
from app.relogio import desativar_simulacao
from app.servidor import app
from tests.helpers import (
    AmbienteIsolado,
    BASE_GENERICA_LAT,
    BASE_GENERICA_LON,
    chamar_api,
    fixture_path,
)


class TestFeedback20261121(unittest.TestCase):
    def setUp(self):
        self.ambiente = AmbienteIsolado()
        self.config = self.ambiente.config
        set_modo_teste(True)
        descartar_banco_teste()
        init_db(modo_teste=True)
        self.conn = get_db(modo_teste=True)

    def tearDown(self):
        desativar_simulacao()
        if getattr(self, "conn", None):
            self.conn.close()
        descartar_banco_teste()
        set_modo_teste(False)
        self.ambiente.limpar()

    # 1. Agrupamento Estrito em Fixture Sintética
    def test_agrupamento_estrito_enderecos_proximos(self):
        res = importar_planilha_para_db(
            fixture_path("rota_agrupamento_estrito.xlsx"),
            self.conn,
            self.config,
        )
        self.assertEqual(res["total_pacotes"], 9)
        self.assertEqual(res["total_paradas"], 8)
        est = obter_estado_completo(self.conn, self.config)

        enderecos_ql32 = [
            "SHDB QL 32 Cj 1 Casa, 10",
            "Quadra SHDB QL 32 Conjunto 1, 12",
            "Quadra SHDB QL 32 Conjunto 1, 14",
        ]
        paradas_ql32 = {}
        for end in enderecos_ql32:
            encontradas = [
                p for p in est["paradas"]
                if " ".join(p["endereco"].split()).startswith(end)
            ]
            self.assertEqual(len(encontradas), 1, f"Esperada 1 parada para '{end}', obtido {len(encontradas)}")
            paradas_ql32[end] = encontradas[0]["id"]
        self.assertEqual(len(set(paradas_ql32.values())), 3)

        par_qi13 = [
            "Quadra SHIS QI 13 Bloco A, 101",
            "Quadra SHIS QI 13 Bloco B, 102",
        ]
        ids_qi13 = []
        for end in par_qi13:
            encontradas = [
                p for p in est["paradas"]
                if " ".join(p["endereco"].split()).startswith(end)
            ]
            self.assertEqual(len(encontradas), 1, f"Esperada 1 parada para '{end}', obtido {len(encontradas)}")
            ids_qi13.append(encontradas[0]["id"])
        self.assertEqual(len(set(ids_qi13)), 2)

        par_qi15 = [
            "Quadra SHIS QI 15 Bloco G, 10",
            "Quadra SHIS QI 15 Bloco G 1, 1, Centro Médico Modelo",
        ]
        ids_qi15 = []
        for end in par_qi15:
            encontradas = [
                p for p in est["paradas"]
                if " ".join(p["endereco"].split()).startswith(end)
            ]
            self.assertEqual(len(encontradas), 1, f"Esperada 1 parada para '{end}', obtido {len(encontradas)}")
            ids_qi15.append(encontradas[0]["id"])
        self.assertEqual(len(set(ids_qi15)), 2)

        parada_agrupada = next(
            p for p in est["paradas"]
            if p["endereco"] == "SHIS QI 11 Conjunto 3, Casa 5"
        )
        self.assertEqual(len(parada_agrupada["pacotes"]), 2)

    # 2. Novos Termos de Comércio
    def test_novos_termos_comercio_e_referencia(self):
        casos_comercio = [
            "SHIS QI 11 Bloco A, Clínica Odontológica",
            "SHIS QI 13, Clínica Orthophysio Exemplo",
            "SHIS QI 15, Escola Classe Exemplo",
            "SHIS QI 17, Espaço Mosaic Exemplo",
            "SHIS QI 09, Clínica Ortho Center",
            "SHIS QI 15, Centro Médico Modelo",
            "Quadra SHIS QI 15 Bloco G 1, 1, Centro Médico Modelo",
        ]
        for end in casos_comercio:
            is_com, score, _ = avaliar_endereco(end)
            self.assertTrue(is_com, f"Deveria classificar como comércio: '{end}' (score={score})")

        casos_residencia = [
            "SHIS QI 19 Conj 14 Casa, 10, perto da Escola",
            "SHIS QI 19 Conj 14 Casa, 10, ao lado da Clínica",
        ]
        for end in casos_residencia:
            is_com, score, _ = avaliar_endereco(end)
            self.assertFalse(is_com, f"Deveria manter residência: '{end}' (score={score})")

    # 3. Snap por Segmento e Travessia em Pista Dupla
    def test_snap_segmento_curva_cos_lat_e_rota_sem_cortar_casas(self):
        p_n1 = [-15.8300, -47.8500]
        p_mid12 = [-15.8297, -47.84925]
        p_n2 = [-15.8300, -47.8485]
        p_n3 = [-15.8312, -47.8485]
        p_n4 = [-15.8312, -47.8500]

        d12 = haversine_metros(*p_n1, *p_mid12) + haversine_metros(*p_mid12, *p_n2)
        d23 = haversine_metros(*p_n2, *p_n3)
        d34 = haversine_metros(*p_n3, *p_n4)
        vel_ms = 30.0 / 3.6

        grafo = {
            "nodes": {
                "n1": p_n1,
                "n2": p_n2,
                "n3": p_n3,
                "n4": p_n4,
            },
            "edges": {
                "n1": [["n2", d12, d12 / vel_ms, [p_n1, p_mid12, p_n2]]],
                "n2": [
                    ["n1", d12, d12 / vel_ms, [p_n2, p_mid12, p_n1]],
                    ["n3", d23, d23 / vel_ms, [p_n2, p_n3]],
                ],
                "n3": [
                    ["n2", d23, d23 / vel_ms, [p_n3, p_n2]],
                    ["n4", d34, d34 / vel_ms, [p_n3, p_n4]],
                ],
                "n4": [["n3", d34, d34 / vel_ms, [p_n4, p_n3]]],
            },
        }

        s_curva = snap_ao_segmento_mais_proximo(-15.82975, -47.84925, grafo)
        self.assertIsNotNone(s_curva)
        self.assertEqual({s_curva["u"], s_curva["v"]}, {"n1", "n2"})
        self.assertGreater(s_curva["frac"], 0.2)
        self.assertLess(s_curva["frac"], 0.8)
        self.assertAlmostEqual(s_curva["dist_ate_u"] + s_curva["dist_ate_v"], d12, places=3)
        self.assertLess(s_curva["dist_snap_m"], 10.0)

        grafo_eixos = {
            "nodes": {
                "a": [-15.8000, -47.8000],
                "b": [-15.8000, -47.7990],
                "c": [-15.8010, -47.8000],
            },
            "edges": {
                "a": [
                    ["b", 107.0, 12.0, [[-15.8000, -47.8000], [-15.8000, -47.7990]]],
                    ["c", 111.0, 12.0, [[-15.8000, -47.8000], [-15.8010, -47.8000]]],
                ],
            },
        }
        s_cos = snap_ao_segmento_mais_proximo(-15.80012, -47.80010, grafo_eixos)
        self.assertIsNotNone(s_cos)
        self.assertEqual((s_cos["u"], s_cos["v"]), ("a", "c"))

        d_rota, t_rota, poly = calcular_rota_entre_pontos(-15.83002, -47.84995, -15.83118, -47.84995, grafo)
        d_reta = haversine_metros(-15.83002, -47.84995, -15.83118, -47.84995)
        self.assertGreater(d_rota, d_reta * 2.5)
        self.assertGreater(t_rota, 0.0)
        self.assertTrue(any(pt[1] > -47.8486 for pt in poly), "Rota cortou em linha reta em vez de seguir a via")

    def test_heuristica_travessia_pista_dupla_e_2opt(self):
        p1 = {"id": 1, "lat": -15.83000, "lon": -47.85000, "quadra": "QI 11", "travada": 0}
        p2 = {"id": 2, "lat": -15.83020, "lon": -47.85000, "quadra": "QI 11", "travada": 0}
        p3 = {"id": 3, "lat": -15.83000, "lon": -47.84800, "quadra": "QI 11", "travada": 0}
        p4_outra_q = {"id": 4, "lat": -15.83020, "lon": -47.85000, "quadra": "QI 13", "travada": 0}

        n1 = [-15.83000, -47.85000]
        n2 = [-15.83020, -47.85000]
        n3 = [-15.83000, -47.84800]
        d13 = haversine_metros(*n1, *n3)
        d32 = haversine_metros(*n3, *n2)
        vel_ms = 30.0 / 3.6

        grafo_pista_dupla = {
            "nodes": {"n1": n1, "n2": n2, "n3": n3},
            "edges": {
                "n1": [["n3", d13, d13 / vel_ms, [n1, n3]]],
                "n3": [["n2", d32, d32 / vel_ms, [n3, n2]]],
                "n2": [["n1", d13 + d32, (d13 + d32) / vel_ms, [n2, n3, n1]]],
            },
        }

        with patch("app.distancias.carregar_grafo", return_value=grafo_pista_dupla):
            matriz = obter_matriz_distancias([p1, p2, p3, p4_outra_q], "AT-PISTA-01", self.conn, self.config)

        d_hav_12 = haversine_metros(p1["lat"], p1["lon"], p2["lat"], p2["lon"])
        self.assertLessEqual(d_hav_12, 35.0)

        dist_12, _ = matriz[(1, 2)]
        self.assertAlmostEqual(dist_12, d_hav_12 * 1.4, places=2)
        self.assertLess(dist_12, 50.0)

        with patch("app.distancias.carregar_grafo", return_value=grafo_pista_dupla):
            matriz_cache = obter_matriz_distancias([p1, p2, p3, p4_outra_q], "AT-PISTA-01", self.conn, self.config)
        self.assertAlmostEqual(matriz_cache[(1, 2)][0], d_hav_12 * 1.4, places=2)

        dist_14, _ = matriz[(1, 4)]
        self.assertGreater(dist_14, 250.0)

        otim = otimizar_2opt([p3, p1, p2], (-15.83000, -47.85010), matriz)
        ids_otim = [p["id"] for p in otim]
        idx1 = ids_otim.index(1)
        idx2 = ids_otim.index(2)
        self.assertEqual(abs(idx1 - idx2), 1)

    # 4. Ações Operacionais + API + Undo
    def test_jogar_final_quadra_rota_e_undo_via_api(self):
        self.conn.execute("""
            INSERT INTO rotas (at_id, data, fase, base_lat, base_lon, regiao, versao)
            VALUES ('AT-JOGAR-01', '2026-11-21', 'EM_ROTA', ?, ?, 'lago-sul', 1)
        """, (BASE_GENERICA_LAT, BASE_GENERICA_LON))
        paradas = [
            (101, 1, -15.831, -47.851, "SHIS QI 11 Conj 1 Casa 1", "QI 11"),
            (102, 2, -15.832, -47.852, "SHIS QI 11 Conj 2 Casa 2", "QI 11"),
            (103, 3, -15.833, -47.853, "SHIS QI 11 Conj 3 Casa 3", "QI 11"),
            (104, 4, -15.841, -47.861, "SHIS QI 13 Conj 1 Casa 1", "QI 13"),
            (105, 5, -15.842, -47.862, "SHIS QI 13 Conj 2 Casa 2", "QI 13"),
        ]
        for pid, ordem, lat, lon, end, quadra in paradas:
            self.conn.execute("""
                INSERT INTO paradas (id, at_id, ordem, lat, lon, endereco, quadra, is_comercio, status, duracao_segundos)
                VALUES (?, 'AT-JOGAR-01', ?, ?, ?, ?, ?, 0, 'pendente', 60.0)
            """, (pid, ordem, lat, lon, end, quadra))
            self.conn.execute("""
                INSERT INTO pacotes (spx_tn, at_id, parada_id, endereco_original, status)
                VALUES (?, 'AT-JOGAR-01', ?, ?, 'pendente')
            """, (f"BR00000000080{pid}A", pid, end))
        self.conn.commit()

        with patch("app.servidor.carregar_config", return_value=self.config):
            code_bad_escopo, _ = chamar_api(app, "POST", "/api/parada/101/jogar-final", {"escopo": "bairro"})
            self.assertEqual(code_bad_escopo, 400)
            code_bad_id, _ = chamar_api(app, "POST", "/api/parada/9999/jogar-final", {"escopo": "rota"})
            self.assertEqual(code_bad_id, 400)

            code_q, est_q = chamar_api(app, "POST", "/api/parada/101/jogar-final", {"escopo": "quadra"})
            self.assertEqual(code_q, 200)
            self.assertEqual([p["id"] for p in est_q["paradas"]], [102, 103, 101, 104, 105])
            p101_q = next(p for p in est_q["paradas"] if p["id"] == 101)
            self.assertEqual(p101_q["travada"], 1)

            code_u1, est_u1 = chamar_api(app, "POST", "/api/desfazer")
            self.assertEqual(code_u1, 200)
            self.assertEqual([p["id"] for p in est_u1["paradas"]], [101, 102, 103, 104, 105])

            code_r, est_r = chamar_api(app, "POST", "/api/parada/101/jogar-final", {"escopo": "rota"})
            self.assertEqual(code_r, 200)
            self.assertEqual([p["id"] for p in est_r["paradas"]], [102, 103, 104, 105, 101])

            code_u2, est_u2 = chamar_api(app, "POST", "/api/desfazer")
            self.assertEqual(code_u2, 200)
            self.assertEqual([p["id"] for p in est_u2["paradas"]], [101, 102, 103, 104, 105])

    def test_mover_pacote_remover_origem_vazia_criar_nova_e_undo(self):
        self.conn.execute("""
            INSERT INTO rotas (at_id, data, fase, base_lat, base_lon, regiao, versao)
            VALUES ('AT-MOVER-01', '2026-11-21', 'PREPARACAO', ?, ?, 'lago-sul', 1)
        """, (BASE_GENERICA_LAT, BASE_GENERICA_LON))
        self.conn.execute("""
            INSERT INTO paradas (id, at_id, ordem, lat, lon, endereco, quadra, is_comercio, status, duracao_segundos)
            VALUES
                (201, 'AT-MOVER-01', 1, -15.831, -47.851, 'SHIS QI 11 Conj 1 Casa 1', 'QI 11', 0, 'pendente', 60.0),
                (202, 'AT-MOVER-01', 2, -15.832, -47.852, 'SHIS QI 11 Conj 2 Casa 2', 'QI 11', 0, 'pendente', 60.0),
                (203, 'AT-MOVER-01', 3, -15.833, -47.853, 'SHIS QI 11 Conj 3 Casa 3', 'QI 11', 0, 'pendente', 60.0)
        """)
        self.conn.execute("""
            INSERT INTO pacotes (spx_tn, at_id, parada_id, endereco_original, stop_shopee, status)
            VALUES
                ('BR000000000901A', 'AT-MOVER-01', 201, 'SHIS QI 11 Conj 1 Casa 1', '1', 'pendente'),
                ('BR000000000902A', 'AT-MOVER-01', 202, 'SHIS QI 11 Conj 2 Casa 2', '2', 'pendente'),
                ('BR000000000903A', 'AT-MOVER-01', 202, 'SHIS QI 11 Conj 2 Casa 2', '2', 'pendente'),
                ('BR000000000904A', 'AT-MOVER-01', 203, 'SHIS QI 11 Conj 3 Casa 3', '3', 'pendente')
        """)
        self.conn.commit()

        with patch("app.servidor.carregar_config", return_value=self.config):
            for bad_payload in [
                {},
                {"destino_parada_ordem": "abc"},
                {"destino_parada_id": True},
                {"destino_parada_ordem": 999},
                {"destino_parada_ordem": 1},
            ]:
                code_bad, _ = chamar_api(app, "POST", "/api/pacote/BR000000000901A/mover", bad_payload)
                self.assertEqual(code_bad, 400, f"Esperado 400 para payload {bad_payload}")

            code_sep1, _ = chamar_api(app, "POST", "/api/pacote/BR000000000901A/mover", {"criar_nova_parada": True})
            self.assertEqual(code_sep1, 400)

            code_inex, _ = chamar_api(app, "POST", "/api/pacote/BR000000000000X/mover", {"destino_parada_ordem": 2})
            self.assertEqual(code_inex, 400)

            code_mv, est_mv = chamar_api(app, "POST", "/api/pacote/BR000000000901A/mover", {"destino_parada_ordem": 2})
            self.assertEqual(code_mv, 200)
            self.assertEqual(len(est_mv["paradas"]), 2)
            self.assertEqual([p["ordem"] for p in est_mv["paradas"]], [1, 2])
            self.assertEqual([p["id"] for p in est_mv["paradas"]], [202, 203])
            spx_na_202 = {pct["spx_tn"] for pct in est_mv["paradas"][0]["pacotes"]}
            self.assertEqual(spx_na_202, {"BR000000000902A", "BR000000000903A", "BR000000000901A"})

            code_u1, est_u1 = chamar_api(app, "POST", "/api/desfazer")
            self.assertEqual(code_u1, 200)
            self.assertEqual(len(est_u1["paradas"]), 3)
            self.assertEqual([p["ordem"] for p in est_u1["paradas"]], [1, 2, 3])
            self.assertEqual([p["id"] for p in est_u1["paradas"]], [201, 202, 203])
            self.assertEqual([pct["spx_tn"] for pct in est_u1["paradas"][0]["pacotes"]], ["BR000000000901A"])

            code_sep, est_sep = chamar_api(app, "POST", "/api/pacote/BR000000000903A/mover", {"criar_nova_parada": True})
            self.assertEqual(code_sep, 200)
            self.assertEqual(len(est_sep["paradas"]), 4)
            self.assertEqual([p["ordem"] for p in est_sep["paradas"]], [1, 2, 3, 4])
            self.assertEqual(est_sep["paradas"][1]["id"], 202)
            self.assertEqual([pct["spx_tn"] for pct in est_sep["paradas"][1]["pacotes"]], ["BR000000000902A"])
            self.assertEqual([pct["spx_tn"] for pct in est_sep["paradas"][2]["pacotes"]], ["BR000000000903A"])
            self.assertEqual(est_sep["paradas"][3]["id"], 203)

            code_u2, est_u2 = chamar_api(app, "POST", "/api/desfazer")
            self.assertEqual(code_u2, 200)
            self.assertEqual(len(est_u2["paradas"]), 3)
            self.assertEqual([p["ordem"] for p in est_u2["paradas"]], [1, 2, 3])
            self.assertEqual({pct["spx_tn"] for pct in est_u2["paradas"][1]["pacotes"]}, {"BR000000000902A", "BR000000000903A"})

    # 5. Verificação de UI/Frontend
    def test_frontend_contem_novos_elementos_e_v10(self):
        with open("static/index.html", encoding="utf-8") as f:
            html = f.read()
        with open("static/app.js", encoding="utf-8") as f:
            js = f.read()
        with open("static/mapa.js", encoding="utf-8") as f:
            mapa_js = f.read()
        with open("static/sw.js", encoding="utf-8") as f:
            sw_js = f.read()

        self.assertIn("ResizeObserver", mapa_js)
        self.assertIn("garantirTamanhoMapa", mapa_js)
        self.assertIn("['modal-detalhes-parada', 'modal-config-parada', 'modal-menu', 'modal-relatorios']", js)
        self.assertIn("e.target === modal", js)

        for elem_id in [
            "btn-config-parada",
            "modal-config-parada",
            "cfg-parada-comercio",
            "cfg-btn-fim-quadra",
            "cfg-btn-fim-rota",
            "cfg-btn-mover-pacote",
            "cfg-btn-separar-nova",
        ]:
            self.assertIn(f'id="{elem_id}"', html)

        self.assertIn("?v=10", html)
        self.assertIn("rotas-shopee-v10", sw_js)


if __name__ == "__main__":
    unittest.main()

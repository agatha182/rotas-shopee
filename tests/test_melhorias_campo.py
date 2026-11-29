import json
import sqlite3
import unittest
from datetime import datetime, timedelta

from app.distancias import gerar_polilinha_trajeto, obter_matriz_distancias
from app.estado import (
    atualizar_status_pacote,
    concluir_parada,
    desfazer_ultima_acao,
    marcar_insucesso_parada,
    obter_estado_completo,
    reordenar_paradas,
)
from app.leitor import extrair_quadra
from app.otimizador import otimizar_sequencia_completa
from app.previsao import calcular_ritmo_e_eta
from app.servidor import obter_base_retorno_coords
from app.validador import refinar_coordenada_malha_local
from tests.helpers import BASE_GENERICA_LAT, BASE_GENERICA_LON, BASE_GENERICA_NOME


class TestMelhoriasCampo(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        from app.db import _criar_tabelas
        _criar_tabelas(self.conn)

        self.conn.execute("""
            INSERT INTO rotas (at_id, data, fase, versao, base_lat, base_lon, priorizar_comercios)
            VALUES ('TESTE-CAMPO-01', '2026-01-20', 'EM_ROTA', 1, ?, ?, 1)
        """, (BASE_GENERICA_LAT, BASE_GENERICA_LON))

        self.conn.execute("""
            INSERT INTO paradas (id, at_id, ordem, lat, lon, endereco, quadra, is_comercio, status)
            VALUES (1, 'TESTE-CAMPO-01', 1, -15.835, -47.850, 'SHIS QI 11 Bloco C', 'QI 11', 1, 'pendente')
        """)
        self.conn.execute("""
            INSERT INTO paradas (id, at_id, ordem, lat, lon, endereco, quadra, is_comercio, status)
            VALUES (2, 'TESTE-CAMPO-01', 2, -15.836, -47.851, 'SHIS QI 11 Conjunto 1', 'QI 11', 0, 'pendente')
        """)
        self.conn.execute("""
            INSERT INTO paradas (id, at_id, ordem, lat, lon, endereco, quadra, is_comercio, status)
            VALUES (3, 'TESTE-CAMPO-01', 3, -15.837, -47.852, 'SHIS QI 11 Conjunto 2', 'QI 11', 0, 'pendente')
        """)
        self.conn.execute("""
            INSERT INTO paradas (id, at_id, ordem, lat, lon, endereco, quadra, is_comercio, status)
            VALUES (4, 'TESTE-CAMPO-01', 4, -15.838, -47.853, 'SHIS QI 11 Conjunto 3', 'QI 11', 0, 'pendente')
        """)
        self.conn.execute("""
            INSERT INTO paradas (id, at_id, ordem, lat, lon, endereco, quadra, is_comercio, status)
            VALUES (5, 'TESTE-CAMPO-01', 5, -15.839, -47.854, 'SHIS QI 11 Conjunto 4', 'QI 11', 0, 'pendente')
        """)

        for pid in range(1, 6):
            self.conn.execute("""
                INSERT INTO pacotes (spx_tn, at_id, parada_id, endereco_original, status)
                VALUES (?, 'TESTE-CAMPO-01', ?, 'Endereco', 'pendente')
            """, (f"BR00000000050{pid}A", pid))

        self.conn.commit()
        self.config = {
            "base_inicial": {
                "nome": BASE_GENERICA_NOME,
                "lat": BASE_GENERICA_LAT,
                "lon": BASE_GENERICA_LON,
            },
            "regioes": {
                "lago-sul": {
                    "arquivo_grafo": "dados/regioes/lago-sul/grafo.json.gz"
                }
            },
        }

    def tearDown(self):
        self.conn.close()

    def test_priorizar_comercios_toggle(self):
        paradas = [
            {"id": 1, "lat": -15.840, "lon": -47.850, "is_comercio": False, "quadra": "QI 11"},
            {"id": 2, "lat": -15.830, "lon": -47.840, "is_comercio": True, "quadra": "QI 15"},
            {"id": 3, "lat": -15.841, "lon": -47.851, "is_comercio": False, "quadra": "QI 11"},
        ]
        origem = (BASE_GENERICA_LAT, BASE_GENERICA_LON)
        matriz = {}

        # Com priorização ativa: comércio (id 2) DEVE ser o primeiro
        res_com, _ = otimizar_sequencia_completa(paradas, origem, matriz, priorizar_comercios=True)
        self.assertEqual(res_com[0]["id"], 2, "Comércio deve ser o primeiro quando priorizar_comercios=True")

        # Sem priorização: paradas mais próximas da base (QI 11) vêm antes da QI 15
        res_sem, _ = otimizar_sequencia_completa(paradas, origem, matriz, priorizar_comercios=False)
        self.assertNotEqual(res_sem[0]["id"], 2, "Comércio não deve ser forçado ao topo quando priorizar_comercios=False")

    def test_previsao_minimo_quatro_entregas(self):
        agora = datetime.now()
        inicio = (agora - timedelta(minutes=40)).strftime("%Y-%m-%dT%H:%M:%S")

        # Cenário A: apenas 2 entregas concluídas
        paradas_2_entregues = [
            {"id": 1, "status": "concluida", "concluida_em": (agora - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S"), "total_pacotes": 1, "duracao_segundos": 60},
            {"id": 2, "status": "concluida", "concluida_em": (agora - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%S"), "total_pacotes": 1, "duracao_segundos": 60},
            {"id": 3, "status": "pendente", "total_pacotes": 1, "duracao_segundos": 60},
            {"id": 4, "status": "pendente", "total_pacotes": 1, "duracao_segundos": 60},
        ]
        res_2 = calcular_ritmo_e_eta(paradas_2_entregues, inicio)
        self.assertFalse(res_2["disponivel"])
        self.assertIsNone(res_2["eta_horario"])
        self.assertEqual(res_2["mensagem"], "Calculando ritmo (2/4)")

        # Cenário B: 4 entregas concluídas -> ritmo e ETA devem estar disponíveis
        paradas_4_entregues = [
            {"id": 1, "status": "concluida", "concluida_em": (agora - timedelta(minutes=35)).strftime("%Y-%m-%dT%H:%M:%S"), "total_pacotes": 1, "duracao_segundos": 60},
            {"id": 2, "status": "concluida", "concluida_em": (agora - timedelta(minutes=25)).strftime("%Y-%m-%dT%H:%M:%S"), "total_pacotes": 1, "duracao_segundos": 60},
            {"id": 3, "status": "concluida", "concluida_em": (agora - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%S"), "total_pacotes": 1, "duracao_segundos": 60},
            {"id": 4, "status": "concluida", "concluida_em": (agora - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S"), "total_pacotes": 1, "duracao_segundos": 60},
            {"id": 5, "status": "pendente", "total_pacotes": 1, "duracao_segundos": 60},
        ]
        res_4 = calcular_ritmo_e_eta(paradas_4_entregues, inicio)
        self.assertTrue(res_4["disponivel"])
        self.assertIsNotNone(res_4["eta_horario"])
        self.assertGreater(res_4["ritmo_paradas_hora"], 0)

    def test_marcar_insucesso_parada_e_desfazer(self):
        res = marcar_insucesso_parada(self.conn, self.config, 1, motivo="Fora da rota")
        self.assertTrue(res["sucesso"])

        p = self.conn.execute("SELECT status, motivo_insucesso FROM paradas WHERE id = 1").fetchone()
        self.assertEqual(p["status"], "insucesso")
        self.assertEqual(p["motivo_insucesso"], "Fora da rota")

        pct = self.conn.execute("SELECT status, motivo_insucesso FROM pacotes WHERE parada_id = 1").fetchone()
        self.assertEqual(pct["status"], "insucesso")

        desf = desfazer_ultima_acao(self.conn, self.config)
        self.assertTrue(desf["sucesso"])

        p_rev = self.conn.execute("SELECT status FROM paradas WHERE id = 1").fetchone()
        self.assertEqual(p_rev["status"], "pendente")
        pct_rev = self.conn.execute("SELECT status FROM pacotes WHERE parada_id = 1").fetchone()
        self.assertEqual(pct_rev["status"], "pendente")

    def test_cache_trajeto_polilinha(self):
        estado1 = obter_estado_completo(self.conn, self.config)
        self.assertTrue(estado1["modificado"])
        self.assertGreater(len(estado1["trajeto"]), 0)

        rota = self.conn.execute("SELECT trajeto_json FROM rotas WHERE at_id = 'TESTE-CAMPO-01'").fetchone()
        self.assertIsNotNone(rota["trajeto_json"])
        trajeto_salvo = json.loads(rota["trajeto_json"])
        self.assertEqual(trajeto_salvo, estado1["trajeto"])

        concluir_parada(self.conn, self.config, 2)
        estado2 = obter_estado_completo(self.conn, self.config)
        self.assertEqual(estado2["trajeto"], trajeto_salvo)

    def test_importar_persiste_trajeto_json(self):
        paradas = [dict(r) for r in self.conn.execute("SELECT * FROM paradas WHERE at_id = 'TESTE-CAMPO-01'").fetchall()]
        trajeto = gerar_polilinha_trajeto(paradas, self.config, ponto_inicial=(BASE_GENERICA_LAT, BASE_GENERICA_LON))
        self.conn.execute("UPDATE rotas SET trajeto_json = ? WHERE at_id = 'TESTE-CAMPO-01'", (json.dumps(trajeto),))
        self.conn.commit()

        row = self.conn.execute("SELECT trajeto_json FROM rotas WHERE at_id = 'TESTE-CAMPO-01'").fetchone()
        self.assertIsNotNone(row["trajeto_json"])
        dados_trajeto = json.loads(row["trajeto_json"])
        self.assertIsInstance(dados_trajeto, list)
        self.assertGreater(len(dados_trajeto), 0)

    def test_otimizacao_circuito_fechado_e_integridade_quadra(self):
        paradas = [
            {"id": 1, "lat": -15.860, "lon": -47.870, "quadra": "QL 24", "status": "pendente"},
            {"id": 2, "lat": -15.850, "lon": -47.860, "quadra": "QL 22", "status": "pendente"},
            {"id": 3, "lat": -15.861, "lon": -47.871, "quadra": "QL 24", "status": "pendente"},
            {"id": 4, "lat": -15.851, "lon": -47.861, "quadra": "QL 22", "status": "pendente"},
            {"id": 5, "lat": -15.862, "lon": -47.872, "quadra": "QL 24", "status": "pendente"},
            {"id": 6, "lat": -15.852, "lon": -47.862, "quadra": "QL 22", "status": "pendente"},
        ]
        origem = (BASE_GENERICA_LAT, BASE_GENERICA_LON)
        retorno = (BASE_GENERICA_LAT, BASE_GENERICA_LON)
        matriz = {}

        seq, _ = otimizar_sequencia_completa(
            paradas, origem, matriz,
            apenas_pendentes=True,
            priorizar_comercios=False,
            retorno_coords=retorno,
        )

        quadras_seq = [p["quadra"] for p in seq]
        transicoes = sum(1 for i in range(len(quadras_seq) - 1) if quadras_seq[i] != quadras_seq[i + 1])
        self.assertEqual(transicoes, 1, f"Deve haver exatamente 1 transição entre 2 quadras, mas houve {transicoes}: {quadras_seq}")

    def test_base_retorno_fixa(self):
        cfg = {"base_inicial": {"lat": BASE_GENERICA_LAT, "lon": BASE_GENERICA_LON}}
        rota_falsa = {"base_lat": -15.820, "base_lon": -47.810, "regiao": "lago-sul"}
        coords = obter_base_retorno_coords(cfg, rota_falsa)
        self.assertEqual(coords, (BASE_GENERICA_LAT, BASE_GENERICA_LON))

    def test_recalcular_do_gps_ignora_ultima_concluida_e_usa_gps_atual(self):
        paradas = [
            {"id": 1, "ordem": 1, "lat": -15.835, "lon": -47.835, "quadra": "QI 25", "status": "concluida", "is_comercio": False},
            {"id": 2, "ordem": 2, "lat": -15.840, "lon": -47.845, "quadra": "QL 22", "status": "pendente", "is_comercio": False},
            {"id": 3, "ordem": 3, "lat": -15.830, "lon": -47.822, "quadra": "QI 26", "status": "pendente", "is_comercio": False},
            {"id": 4, "ordem": 4, "lat": -15.822, "lon": -47.810, "quadra": "QL 28", "status": "pendente", "is_comercio": False},
        ]
        gps_atual = (-15.8301, -47.8221)
        retorno = (BASE_GENERICA_LAT, BASE_GENERICA_LON)
        matriz = obter_matriz_distancias(
            paradas, "TESTE-CAMPO-01", self.conn, self.config,
            ponto_origem={"id": -1, "lat": retorno[0], "lon": retorno[1]},
            ponto_gps={"id": -2, "lat": gps_atual[0], "lon": gps_atual[1]},
        )
        seq, _ = otimizar_sequencia_completa(
            paradas, gps_atual, matriz,
            apenas_pendentes=True,
            priorizar_comercios=False,
            retorno_coords=retorno,
        )
        pendentes_seq = [p for p in seq if p["status"] != "concluida"]
        self.assertEqual(pendentes_seq[0]["id"], 3, "A primeira parada pendente após recalcular do GPS deve ser a mais próxima do GPS atual (#3 na QI 26)")
        self.assertEqual(pendentes_seq[-1]["id"], 2, "A última parada antes de retornar à Base de Saída deve ser a QL 22 (#2)")

    def test_destrava_paradas_e_metricas_pacotes_insucesso(self):
        reordenar_paradas(self.conn, self.config, [5, 4, 3, 2, 1])
        travadas_antes = [r["travada"] for r in self.conn.execute("SELECT travada FROM paradas WHERE at_id = 'TESTE-CAMPO-01'").fetchall()]
        self.assertTrue(all(t == 1 for t in travadas_antes))

        marcar_insucesso_parada(self.conn, self.config, 1, motivo="Ausente")
        for pid in (2, 3, 4, 5):
            concluir_parada(self.conn, self.config, pid)
        est = obter_estado_completo(self.conn, self.config)
        self.assertEqual(est["metricas"]["pacotes_pendentes"], 0)
        self.assertEqual(est["metricas"]["pacotes_insucesso"], 1)

    def test_parada_multipacote_parcial_nao_some_e_desfazer_restaura(self):
        self.conn.execute("""
            INSERT INTO pacotes (spx_tn, at_id, parada_id, endereco_original, status)
            VALUES ('BR000000000599A', 'TESTE-CAMPO-01', 1, 'SHIS QI 11 Bloco C', 'pendente')
        """)
        self.conn.commit()

        atualizar_status_pacote(self.conn, self.config, "BR000000000501A", "entregue")
        estado = obter_estado_completo(self.conn, self.config)
        p1 = next(p for p in estado["paradas"] if p["id"] == 1)
        self.assertEqual(p1["status"], "parcial")

        self.assertEqual(estado["metricas"]["paradas_concluidas"], 0)
        self.assertEqual(estado["metricas"]["paradas_pendentes"], 5)
        self.assertEqual(estado["metricas"]["pacotes_entregues"], 1)

        seq, _ = otimizar_sequencia_completa(estado["paradas"], (BASE_GENERICA_LAT, BASE_GENERICA_LON), {}, apenas_pendentes=True)
        p1_otim = next(p for p in seq if p["id"] == 1)
        self.assertEqual(p1_otim["status"], "parcial")

        desfazer_ultima_acao(self.conn, self.config)
        p1_rev = self.conn.execute("SELECT status FROM paradas WHERE id = 1").fetchone()
        self.assertEqual(p1_rev["status"], "pendente")

    def test_eta_desconta_pausa_longa_automaticamente(self):
        agora_dt = datetime.now()
        inicio = (agora_dt - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%S")
        paradas = []
        for i in range(1, 7):
            t_ent = agora_dt - timedelta(minutes=360 - i * 10)
            paradas.append({
                "id": i,
                "status": "concluida",
                "concluida_em": t_ent.strftime("%Y-%m-%dT%H:%M:%S"),
                "total_pacotes": 1,
                "duracao_segundos": 90.0,
            })
        paradas.append({
            "id": 7,
            "status": "concluida",
            "concluida_em": (agora_dt - timedelta(minutes=12)).strftime("%Y-%m-%dT%H:%M:%S"),
            "total_pacotes": 2,
            "duracao_segundos": 90.0,
        })
        paradas.append({
            "id": 8,
            "status": "concluida",
            "concluida_em": (agora_dt - timedelta(minutes=4)).strftime("%Y-%m-%dT%H:%M:%S"),
            "total_pacotes": 2,
            "duracao_segundos": 90.0,
        })
        for i in range(9, 14):
            paradas.append({
                "id": i,
                "status": "pendente",
                "total_pacotes": 1,
                "duracao_segundos": 90.0,
                "is_comercio": False,
            })

        res = calcular_ritmo_e_eta(paradas, inicio)
        self.assertTrue(res["disponivel"])
        self.assertGreater(res["ritmo_paradas_hora"], 5.5)
        self.assertGreater(res["ritmo_pacotes_hora"], 7.0)
        self.assertGreater(res["tempo_pausa_min"], 200)
        self.assertLessEqual(res["minutos_restantes"], 30)

    def test_correcao_coordenadas_rua_errada_e_separacao_qi_ql(self):
        # 1. SMDB Conjunto 3 Lote 7 com coordenada deslocada na via principal (-15.869, -47.871)
        lat1, lon1, nota1 = refinar_coordenada_malha_local(
            "SMDB Conjunto 3 Lote 7, Casa 1",
            -15.869, -47.871
        )
        self.assertIsNotNone(nota1)
        self.assertAlmostEqual(lat1, -15.873578, places=3)
        self.assertAlmostEqual(lon1, -47.867998, places=3)

        # 2. SHIS QI 26 Conjunto 10 com coordenada deslocada (-15.829, -47.815)
        lat2, lon2, nota2 = refinar_coordenada_malha_local(
            "Quadra SHIS QI 26 Conjunto 10, Casa 1",
            -15.829, -47.815
        )
        self.assertIsNotNone(nota2)
        self.assertAlmostEqual(lat2, -15.825407, places=3)
        self.assertAlmostEqual(lon2, -47.812952, places=3)

        # 3. SHIS QI 23 Conjunto 7 com coordenada deslocada (-15.849, -47.848)
        lat3, lon3, nota3 = refinar_coordenada_malha_local(
            "Quadra SHIS QI 23 Conjunto 7, Casa 1",
            -15.849, -47.848
        )
        self.assertIsNotNone(nota3)
        self.assertAlmostEqual(lat3, -15.845309, places=3)
        self.assertAlmostEqual(lon3, -47.845083, places=3)

        # 4. Extração de quadra de SMDB Conjunto
        self.assertEqual(extrair_quadra("Conjunto SMDB Conjunto 12 Lote 1, Casa 1"), "SMDB 12")
        self.assertEqual(extrair_quadra("Conjunto SMDB Conjunto 28-A, Lote 1"), "SMDB 28")


if __name__ == "__main__":
    unittest.main()

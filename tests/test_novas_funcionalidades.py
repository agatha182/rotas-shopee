"""
Testes unitários para funcionalidades principais:
1. Métricas da Rota Shopee vs Otimizada em app/estado.py
2. Endpoints de listagem de relatórios em app/servidor.py
3. Reimportação de rota finalizada reseta fase para PREPARACAO
"""

import unittest
from unittest.mock import patch

from app.db import descartar_banco_teste, get_db, init_db, set_modo_teste
from app.estado import obter_estado_completo
from app.leitor import importar_planilha_para_db
from app.servidor import app
from tests.helpers import (
    AmbienteIsolado,
    BASE_GENERICA_LAT,
    BASE_GENERICA_LON,
    chamar_api,
    fixture_path,
)


class TestNovasFuncionalidades(unittest.TestCase):

    def setUp(self):
        self.ambiente = AmbienteIsolado()
        self.config = self.ambiente.config
        set_modo_teste(True)
        descartar_banco_teste()
        init_db(modo_teste=True)
        self.conn = get_db(modo_teste=True)
        self.conn.execute("DELETE FROM rotas")
        self.conn.execute("DELETE FROM paradas")
        self.conn.commit()

    def tearDown(self):
        if getattr(self, "conn", None):
            self.conn.close()
        descartar_banco_teste()
        set_modo_teste(False)
        self.ambiente.limpar()

    def test_metricas_shopee_vs_otimizada(self):
        at_id = "TESTE_METRICAS_01"
        self.conn.execute("""
            INSERT INTO rotas (at_id, data, fase, base_lat, base_lon, regiao, versao)
            VALUES (?, '2026-01-01', 'EM_ROTA', ?, ?, 'lago-sul', 1)
        """, (at_id, BASE_GENERICA_LAT, BASE_GENERICA_LON))

        self.conn.execute("""
            INSERT INTO paradas (at_id, ordem, lat, lon, endereco, quadra, is_comercio, seq_shopee, status)
            VALUES (?, 1, -15.834, -47.877, 'Endereço 1', 'QI 9', 0, '2', 'pendente')
        """, (at_id,))
        self.conn.execute("""
            INSERT INTO paradas (at_id, ordem, lat, lon, endereco, quadra, is_comercio, seq_shopee, status)
            VALUES (?, 2, -15.830, -47.870, 'Endereço 2', 'QI 11', 1, '1', 'pendente')
        """, (at_id,))
        self.conn.commit()

        estado = obter_estado_completo(self.conn, self.config)
        metricas = estado.get("metricas", {})

        self.assertIn("distancia_km", metricas)
        self.assertIn("distancia_shopee_km", metricas)
        self.assertIn("tempo_shopee_min", metricas)
        self.assertIn("economia_km", metricas)
        self.assertIn("economia_pct", metricas)
        self.assertIn("economia_tempo_min", metricas)

        self.assertGreater(metricas["distancia_km"], 0)
        self.assertGreater(metricas["distancia_shopee_km"], 0)

    def test_api_relatorios(self):
        with patch("app.servidor.carregar_config", return_value=self.config):
            code, dados = chamar_api(app, "GET", "/api/relatorios")
        self.assertEqual(code, 200)
        self.assertIsInstance(dados, list)

    def test_validacao_cache_estado(self):
        at_id = "TESTE_CACHE_01"
        self.conn.execute("""
            INSERT INTO rotas (at_id, data, fase, base_lat, base_lon, regiao, versao)
            VALUES (?, '2026-01-01', 'EM_ROTA', ?, ?, 'lago-sul', 1)
        """, (at_id, BASE_GENERICA_LAT, BASE_GENERICA_LON))
        self.conn.commit()

        # 1. Quando versão, at_id e fase batem exatamente: retorna modificado = False
        res1 = obter_estado_completo(self.conn, self.config, versao_cliente=1, at_id_cliente=at_id, fase_cliente='EM_ROTA')
        self.assertFalse(res1.get("modificado"))

        # 2. Quando a versão bate (1), mas a fase do cliente era PREPARACAO: retorna modificado = True
        res2 = obter_estado_completo(self.conn, self.config, versao_cliente=1, at_id_cliente=at_id, fase_cliente='PREPARACAO')
        self.assertTrue(res2.get("modificado"))

        # 3. Quando a versão bate (1), mas o at_id é de outra rota: retorna modificado = True
        res3 = obter_estado_completo(self.conn, self.config, versao_cliente=1, at_id_cliente='OUTRO_AT', fase_cliente='EM_ROTA')
        self.assertTrue(res3.get("modificado"))

    def test_reimportar_rota_finalizada_reseta_preparacao(self):
        arquivo = fixture_path("rota_parcial.xlsx")
        res = importar_planilha_para_db(arquivo, self.conn, self.config)
        at_id = res["at_id"]

        # Simula finalização da rota e entrega de pacotes
        self.conn.execute(
            "UPDATE rotas SET fase = 'FINALIZADA', finalizado_em = '2026-01-02T10:00:00', inicio_em = '2026-01-02T08:00:00' WHERE at_id = ?",
            (at_id,)
        )
        self.conn.execute("UPDATE pacotes SET status = 'entregue' WHERE at_id = ?", (at_id,))
        self.conn.commit()

        # Reimporta a mesma planilha (como quando o usuário clica em Usar na lista)
        importar_planilha_para_db(arquivo, self.conn, self.config)

        # Valida que a rota voltou para PREPARACAO e campos limpos
        rota = self.conn.execute("SELECT * FROM rotas WHERE at_id = ?", (at_id,)).fetchone()
        self.assertEqual(rota["fase"], "PREPARACAO")
        self.assertIsNone(rota["finalizado_em"])
        self.assertIsNone(rota["inicio_em"])

        # Valida que obter_estado_completo reconhece como ativa
        estado = obter_estado_completo(self.conn, self.config)
        self.assertEqual(estado["fase"], "PREPARACAO")

        # Valida que os pacotes foram reiniciados como pendentes
        pacotes = self.conn.execute("SELECT status FROM pacotes WHERE at_id = ?", (at_id,)).fetchall()
        for p in pacotes:
            self.assertEqual(p["status"], "pendente")


if __name__ == "__main__":
    unittest.main()

import unittest
from contextlib import closing

from app.db import descartar_banco_teste, get_db, init_db, set_modo_teste
from app.distancias import obter_matriz_distancias
from app.leitor import importar_planilha_para_db
from app.otimizador import otimizar_sequencia_completa
from tests.helpers import AmbienteIsolado, fixture_path


class TestOtimizadorTSP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ambiente = AmbienteIsolado()
        cls.config = cls.ambiente.config
        set_modo_teste(True)
        init_db(modo_teste=True)

    @classmethod
    def tearDownClass(cls):
        descartar_banco_teste()
        set_modo_teste(False)
        cls.ambiente.limpar()

    def test_otimizacao_comercio_antes_de_casas(self):
        with closing(get_db(modo_teste=True)) as conn:
            res = importar_planilha_para_db(fixture_path("rota_padrao.xlsx"), conn, self.config)
            at_id = res["at_id"]

            rows = conn.execute("SELECT * FROM paradas WHERE at_id = ? ORDER BY ordem", (at_id,)).fetchall()
            paradas = [dict(r) for r in rows]

            origem = (self.config["base_inicial"]["lat"], self.config["base_inicial"]["lon"])
            matriz = obter_matriz_distancias(paradas, at_id, conn, self.config)

            resultado, metricas = otimizar_sequencia_completa(paradas, origem, matriz, apenas_pendentes=True)

        self.assertEqual(len(resultado), len(paradas))
        self.assertGreater(metricas["distancia_km"], 0.0)

        # Regra de Ouro: TODOS os comércios devem vir antes de todas as casas
        passou_primeira_casa = False
        comercio_apos_casa = False

        for p in resultado:
            if not p["is_comercio"]:
                passou_primeira_casa = True
            elif passou_primeira_casa:
                comercio_apos_casa = True
                break

        self.assertFalse(comercio_apos_casa, "Nenhum comércio pode ser visitado após o início das entregas residenciais!")


if __name__ == "__main__":
    unittest.main()

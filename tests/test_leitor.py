import glob
import os
import unittest
from contextlib import closing

from app.db import descartar_banco_teste, get_db, init_db, set_modo_teste
from app.leitor import importar_planilha_para_db
from tests.helpers import AmbienteIsolado, FIXTURES_DIR, fixture_path


class TestLeitorEIngestao(unittest.TestCase):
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

    def test_todas_as_fixtures_importam_sem_erro(self):
        with closing(get_db(modo_teste=True)) as conn:
            planilhas = sorted(glob.glob(os.path.join(FIXTURES_DIR, "*.xlsx")))
            self.assertGreater(len(planilhas), 0, "Deveria encontrar planilhas sintéticas em tests/fixtures/")

            for f in planilhas:
                res = importar_planilha_para_db(f, conn, self.config)
                self.assertIsNotNone(res["at_id"])
                self.assertGreater(res["total_pacotes"], 0)
                self.assertGreater(res["total_paradas"], 0)

    def test_agrupamento_paradas_multiplos_pacotes(self):
        with closing(get_db(modo_teste=True)) as conn:
            res = importar_planilha_para_db(fixture_path("rota_padrao.xlsx"), conn, self.config)
            self.assertEqual(res["total_pacotes"], 16)
            self.assertEqual(res["total_paradas"], 13)
            self.assertEqual(res["total_comercios"], 4)

    def test_idempotencia_parcial_e_completo(self):
        with closing(get_db(modo_teste=True)) as conn:
            importar_planilha_para_db(fixture_path("rota_parcial.xlsx"), conn, self.config)
            res_comp = importar_planilha_para_db(fixture_path("rota_completa.xlsx"), conn, self.config)
            count = conn.execute(
                "SELECT COUNT(*) as c FROM pacotes WHERE at_id = ?",
                (res_comp["at_id"],)
            ).fetchone()["c"]
            self.assertEqual(count, 10)

    def test_deteccao_outlier_fora_da_area(self):
        with closing(get_db(modo_teste=True)) as conn:
            res = importar_planilha_para_db(fixture_path("rota_anomalias.xlsx"), conn, self.config)
            self.assertEqual(res["total_fora_da_area"], 1)

    def test_deteccao_inconsistencias_geocoding_shopee(self):
        with closing(get_db(modo_teste=True)) as conn:
            res_anom = importar_planilha_para_db(fixture_path("rota_anomalias.xlsx"), conn, self.config)
            self.assertEqual(res_anom["total_suspeitos"], 2)

            paradas = conn.execute(
                "SELECT alerta_inconsistencia FROM paradas WHERE at_id = ? AND suspeito = 1",
                (res_anom["at_id"],)
            ).fetchall()
            alertas = " ".join(r["alerta_inconsistencia"] or "" for r in paradas)
            self.assertIn("73310-000", alertas)
            self.assertIn("Área Militar", alertas)


if __name__ == "__main__":
    unittest.main()

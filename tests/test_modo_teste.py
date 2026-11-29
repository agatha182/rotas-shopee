import os
import unittest
from contextlib import closing

from app.db import descartar_banco_teste, get_caminho_banco, get_db, init_db, set_modo_teste
from app.estado import (
    concluir_parada,
    dar_largada,
    desfazer_ultima_acao,
    obter_estado_completo,
    solicitar_encerramento,
)
from app.leitor import importar_planilha_para_db
from app.relatorio import gerar_relatorio_encerramento
from tests.helpers import AmbienteIsolado, fixture_path


class TestModoTesteIsolado(unittest.TestCase):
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

    def test_ciclo_completo_e_isolamento(self):
        with closing(get_db(modo_teste=True)) as conn:
            res = importar_planilha_para_db(fixture_path("rota_padrao.xlsx"), conn, self.config)
            at_id = res["at_id"]

            # 1. Verifica estado inicial de preparação
            est1 = obter_estado_completo(conn, self.config)
            self.assertEqual(est1["fase"], "PREPARACAO")

            # 2. Dá largada
            dar_largada(conn, at_id)
            est2 = obter_estado_completo(conn, self.config)
            self.assertEqual(est2["fase"], "EM_ROTA")

            # 3. Conclui primeira parada
            p1 = est2["paradas"][0]
            concluir_parada(conn, self.config, p1["id"])

            est3 = obter_estado_completo(conn, self.config)
            p1_atualizada = next(p for p in est3["paradas"] if p["id"] == p1["id"])
            self.assertEqual(p1_atualizada["status"], "concluida")

            # 4. Desfaz a ação
            res_undo = desfazer_ultima_acao(conn, self.config)
            self.assertTrue(res_undo["sucesso"])

            est4 = obter_estado_completo(conn, self.config)
            p1_revertida = next(p for p in est4["paradas"] if p["id"] == p1["id"])
            self.assertEqual(p1_revertida["status"], "pendente")

            # 5. Solicita encerramento e gera relatório em diretório temporário isolado
            solicitar_encerramento(conn)
            resumo = gerar_relatorio_encerramento(conn, self.config, at_id)
            self.assertEqual(resumo["at_id"], at_id)
            self.assertGreater(resumo["total_pacotes"], 0)
            arquivos_rel = os.listdir(self.ambiente.pasta_relatorios)
            self.assertTrue(any(f.endswith(".csv") for f in arquivos_rel))
            self.assertTrue(any(f.endswith(".json") for f in arquivos_rel))

            # 6. Verifica que o banco de teste isolado foi usado e não o banco padrão
            caminho_teste = get_caminho_banco(modo_teste=True)
            self.assertIn("rotas_teste.db", caminho_teste)
            self.assertTrue(caminho_teste.startswith(self.ambiente.root))


if __name__ == "__main__":
    unittest.main()

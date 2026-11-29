"""
Testes de seguranca da aplicacao e exportacao de relatorios:
- Rejeicao de path traversal em /api/romaneio/importar e /api/teste/iniciar
- Validacao de upload em /api/importar (tamanho, extensao, magic bytes, zip corrompido)
- Restricao da rota /dados/
- Neutralizacao de formula injection em CSV e sanitizacao de at_id em app/relatorio.py
- JSON malformado retornando JSON 400 e rejeicao de coordenadas invalidas
- Rejeicao de Origin divergente em requisicoes mutantes, headers de seguranca e api_token
"""

import csv
import os
import tempfile
import unittest
from unittest.mock import patch

from app.db import descartar_banco_teste, get_db, init_db, set_modo_teste
from app.relatorio import gerar_relatorio_encerramento
from app.servidor import MAX_UPLOAD_BYTES, app
from tests.helpers import AmbienteIsolado, BASE_GENERICA_LAT, BASE_GENERICA_LON, chamar_api


def _montar_multipart(campo: str, nome_arquivo: str, conteudo: bytes, campos_extra=None):
    boundary = "----RotasShopeeBoundary7d9a"
    partes = []
    if campos_extra:
        for k, v in campos_extra.items():
            partes.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
                f"{v}\r\n".encode("utf-8")
            )
    partes.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{campo}"; filename="{nome_arquivo}"\r\n'
            f"Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n"
        ).encode("utf-8")
        + conteudo
        + b"\r\n"
    )
    partes.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(partes)
    content_type = f"multipart/form-data; boundary={boundary}"
    return body, content_type


class TestSeguranca(unittest.TestCase):
    def setUp(self):
        self.ambiente = AmbienteIsolado()
        self.config = self.ambiente.config
        set_modo_teste(True)
        descartar_banco_teste()
        init_db(modo_teste=True)
        self.conn = get_db(modo_teste=True)

    def tearDown(self):
        if getattr(self, "conn", None):
            self.conn.close()
        descartar_banco_teste()
        set_modo_teste(False)
        self.ambiente.limpar()

    def test_rejeita_path_traversal_importar_e_teste_iniciar(self):
        with tempfile.TemporaryDirectory(prefix="fora_escopo_") as dir_externo:
            xlsx_externo = os.path.join(dir_externo, "externo.xlsx")
            with open(xlsx_externo, "wb") as f:
                f.write(b"PK\x03\x04conteudo")

            caminhos_invalidos = [
                "../../etc/passwd",
                "/etc/passwd",
                "../config.json",
                xlsx_externo,
            ]

            with patch("app.servidor.carregar_config", return_value=self.config):
                for caminho in caminhos_invalidos:
                    code_imp, body_imp = chamar_api(
                        app, "POST", "/api/romaneio/importar", {"caminho": caminho}
                    )
                    self.assertEqual(code_imp, 400, f"Esperado 400 para caminho={caminho}")
                    self.assertIsInstance(body_imp, dict)
                    self.assertIn("erro", body_imp)

                    code_tst, body_tst = chamar_api(
                        app, "POST", "/api/teste/iniciar", {"arquivo": caminho}
                    )
                    self.assertEqual(code_tst, 400, f"Esperado 400 para arquivo={caminho}")
                    self.assertIsInstance(body_tst, dict)
                    self.assertIn("erro", body_tst)

                code_reg, body_reg = chamar_api(
                    app,
                    "POST",
                    "/api/romaneio/importar",
                    {"caminho": "tests/fixtures/rota_padrao.xlsx", "regiao": "../lago-sul"},
                )
                self.assertEqual(code_reg, 400)
                self.assertIn("erro", body_reg)

    def test_validacao_upload_importar(self):
        with patch("app.servidor.carregar_config", return_value=self.config):
            # 1. Extensao nao .xlsx -> 400
            body_csv, ct_csv = _montar_multipart("arquivo", "dados.csv", b"a,b\n1,2\n")
            code_csv, resp_csv = chamar_api(
                app, "POST", "/api/importar", raw_body=body_csv, content_type=ct_csv
            )
            self.assertEqual(code_csv, 400)
            self.assertIn("erro", resp_csv)

            # 2. Magic bytes invalidos (nao ZIP) -> 400
            body_fake, ct_fake = _montar_multipart("arquivo", "falso.xlsx", b"NAO_E_UM_ZIP_VALIDO")
            code_fake, resp_fake = chamar_api(
                app, "POST", "/api/importar", raw_body=body_fake, content_type=ct_fake
            )
            self.assertEqual(code_fake, 400)
            self.assertIn("erro", resp_fake)

            # 3. Magic bytes ZIP validos mas arquivo corrompido -> 400 JSON sem vazar traceback
            body_corrupt, ct_corrupt = _montar_multipart("arquivo", "corrompido.xlsx", b"PK\x03\x04corrompido")
            code_corrupt, resp_corrupt = chamar_api(
                app, "POST", "/api/importar", raw_body=body_corrupt, content_type=ct_corrupt
            )
            self.assertEqual(code_corrupt, 400)
            self.assertIsInstance(resp_corrupt, dict)
            self.assertIn("erro", resp_corrupt)

            # 4. Tamanho acima de MAX_UPLOAD_BYTES -> 413
            body_big, ct_big = _montar_multipart(
                "arquivo",
                "grande.xlsx",
                b"PK\x03\x04" + b"0" * (MAX_UPLOAD_BYTES + 10),
            )
            code_big, resp_big = chamar_api(
                app,
                "POST",
                "/api/importar",
                raw_body=body_big,
                content_type=ct_big,
            )
            self.assertEqual(code_big, 413)
            self.assertIn("erro", resp_big)

    def test_restricao_rota_dados(self):
        with patch("app.servidor.carregar_config", return_value=self.config):
            rotas_bloqueadas = [
                "/dados/rotas_teste.db",
                "/dados/regioes/lago-sul/grafo.json.gz",
                "/dados/regioes/lago-sul/malha_viaria.json.gz",
                "/dados/regioes/regiao-inexistente/mapa.pmtiles",
                "/dados/regioes/..%2F..%2F/mapa.pmtiles",
            ]
            for rota in rotas_bloqueadas:
                code, _ = chamar_api(app, "GET", rota)
                self.assertEqual(code, 404, f"Rota {rota} deveria retornar 404")

    def test_csv_formula_injection_e_sanitizacao_at_id(self):
        at_id_perigoso = "AT20260105/../INJ"
        self.conn.execute("""
            INSERT INTO rotas (at_id, data, fase, importado_em, base_lat, base_lon, regiao, versao)
            VALUES (?, '2026-01-05', 'EM_ROTA', '2026-01-05T08:00:00', ?, ?, 'lago-sul', 1)
        """, (at_id_perigoso, BASE_GENERICA_LAT, BASE_GENERICA_LON))
        self.conn.execute("""
            INSERT INTO paradas (id, at_id, ordem, lat, lon, endereco, quadra, is_comercio, status)
            VALUES (1, ?, 1, -15.835, -47.850, '=CMD|calc', 'QI 11', 0, 'insucesso')
        """, (at_id_perigoso,))

        payloads_formula = [
            ("=BR001", "+MOTIVO", "=ENDERECO", "-BAIRRO", "@71600"),
            ("\tBR002", "\rMOTIVO", "+ENDERECO", "@BAIRRO", "-71600"),
        ]
        for idx, (spx, mot, end, bai, cep) in enumerate(payloads_formula, start=1):
            self.conn.execute("""
                INSERT INTO pacotes (spx_tn, at_id, parada_id, endereco_original, bairro, cep, status, motivo_insucesso, atualizado_em)
                VALUES (?, ?, 1, ?, ?, ?, 'insucesso', ?, '2026-01-05T09:00:00')
            """, (spx, at_id_perigoso, end, bai, cep, mot))
        self.conn.commit()

        resumo = gerar_relatorio_encerramento(self.conn, self.config, at_id_perigoso)
        self.assertEqual(resumo["at_id"], at_id_perigoso)

        arquivos = os.listdir(self.ambiente.pasta_relatorios)
        csvs = [f for f in arquivos if f.endswith(".csv")]
        jsons = [f for f in arquivos if f.endswith(".json")]
        self.assertEqual(len(csvs), 1)
        self.assertEqual(len(jsons), 1)
        self.assertNotIn("..", csvs[0])

        with open(os.path.join(self.ambiente.pasta_relatorios, csvs[0]), "r", encoding="utf-8") as f:
            linhas = list(csv.reader(f))

        self.assertEqual(len(linhas), 3)
        for linha in linhas[1:]:
            # SPX TN, Motivo Insucesso, Endereco, Bairro, CEP
            for col_idx in (0, 3, 4, 5, 6):
                celula = linha[col_idx]
                self.assertTrue(
                    celula.startswith("'"),
                    f"Celula perigosa '{celula}' nao foi neutralizada com aspa simples",
                )

    def test_json_malformado_retorna_400_e_rejeita_coordenadas_invalidas(self):
        with patch("app.servidor.carregar_config", return_value=self.config):
            for rota in [
                "/api/parada/1/coordenada",
                "/api/otimizar",
                "/api/teste/posicao",
                "/api/romaneio/importar",
            ]:
                code, body = chamar_api(
                    app,
                    "POST",
                    rota,
                    raw_body=b"{json-malformado",
                    content_type="application/json",
                )
                self.assertEqual(code, 400, f"Esperado 400 JSON em {rota}, obtido {code}")
                self.assertIsInstance(body, dict)
                self.assertIn("erro", body)

            # JSON raiz que nao e dict tambem deve retornar 400
            code_arr, body_arr = chamar_api(
                app,
                "POST",
                "/api/teste/posicao",
                raw_body=b"[1, 2, 3]",
                content_type="application/json",
            )
            self.assertEqual(code_arr, 400)
            self.assertIn("erro", body_arr)

            # Coordenadas invalidas (fora dos limites, string, booleano, NaN)
            coords_invalidas = [
                {"lat": 95.0, "lon": -47.8},
                {"lat": -95.0, "lon": -47.8},
                {"lat": -15.8, "lon": 185.0},
                {"lat": -15.8, "lon": -185.0},
                {"lat": "abc", "lon": -47.8},
                {"lat": True, "lon": -47.8},
                {"lat": "nan", "lon": -47.8},
                {"lat": "inf", "lon": -47.8},
            ]
            for payload in coords_invalidas:
                code_p, body_p = chamar_api(app, "POST", "/api/teste/posicao", payload)
                self.assertEqual(code_p, 400, f"Esperado 400 em /api/teste/posicao para {payload}")
                self.assertIn("erro", body_p)

                code_c, body_c = chamar_api(app, "POST", "/api/parada/1/coordenada", payload)
                self.assertEqual(code_c, 400, f"Esperado 400 em /api/parada/1/coordenada para {payload}")
                self.assertIn("erro", body_c)

    def test_origin_divergente_rejeitada_e_headers_e_api_token(self):
        with patch("app.servidor.carregar_config", return_value=self.config):
            # Origin diferente de Host -> 403
            code_csrf, body_csrf = chamar_api(
                app,
                "POST",
                "/api/teste/posicao",
                payload={},
                headers={"Host": "localhost:8090", "Origin": "http://evil.example:8090"},
            )
            self.assertEqual(code_csrf, 403)
            self.assertIsInstance(body_csrf, dict)
            self.assertIn("erro", body_csrf)

            # Origin igual ao Host -> permitido (200)
            code_ok, _ = chamar_api(
                app,
                "POST",
                "/api/teste/posicao",
                payload={},
                headers={"Host": "localhost:8090", "Origin": "http://localhost:8090"},
            )
            self.assertEqual(code_ok, 200)

        # Verifica headers de seguranca diretamente no WSGI
        from wsgiref.util import setup_testing_defaults

        env = {}
        setup_testing_defaults(env)
        env["REQUEST_METHOD"] = "GET"
        env["PATH_INFO"] = "/api/regioes"
        headers_holder = {}

        def _start(status, hdrs, exc_info=None):
            headers_holder["headers"] = {k.lower(): v for k, v in hdrs}

        with patch("app.servidor.carregar_config", return_value=self.config):
            b"".join(app(env, _start))
        self.assertEqual(headers_holder["headers"].get("x-content-type-options"), "nosniff")
        self.assertEqual(headers_holder["headers"].get("x-frame-options"), "DENY")
        self.assertEqual(headers_holder["headers"].get("referrer-policy"), "no-referrer")

        # Token de API opcional
        cfg_com_token = dict(self.config)
        cfg_com_token["servidor"] = dict(self.config["servidor"], api_token="segredo-teste-123")
        with patch("app.servidor.carregar_config", return_value=cfg_com_token):
            code_sem_tok, _ = chamar_api(app, "GET", "/api/regioes")
            self.assertEqual(code_sem_tok, 401)

            code_tok_err, _ = chamar_api(
                app, "GET", "/api/regioes", headers={"Authorization": "Bearer errado"}
            )
            self.assertEqual(code_tok_err, 401)

            code_tok_ok, _ = chamar_api(
                app, "GET", "/api/regioes", headers={"Authorization": "Bearer segredo-teste-123"}
            )
            self.assertEqual(code_tok_ok, 200)


if __name__ == "__main__":
    unittest.main()

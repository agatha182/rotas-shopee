from datetime import datetime, timedelta
import unittest
from unittest.mock import patch

from app.db import descartar_banco_teste, get_db, init_db, set_modo_teste
from app.estado import (
    atualizar_coordenada_parada,
    atualizar_status_pacote,
    concluir_parada,
    desfazer_ultima_acao,
    marcar_insucesso_parada,
    obter_estado_completo,
    dar_largada,
)
from app.leitor import extrair_quadra, importar_planilha_para_db
from app.otimizador import otimizar_2opt
from app.previsao import calcular_ritmo_e_eta
from app.relogio import ativar_simulacao, desativar_simulacao
from app.servidor import app
from app.validador import normalizar_chave_endereco, refinar_coordenada_malha_local
from tests.helpers import (
    AmbienteIsolado,
    BASE_GENERICA_LAT,
    BASE_GENERICA_LON,
    chamar_api,
    fixture_path,
)


class TestFeedback20261115(unittest.TestCase):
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

    def test_cronometro_play_pause_ignora_ocorrencias_em_casa(self):
        t0 = datetime(2026, 11, 15, 8, 30, 0)
        ativar_simulacao(fator=1.0, horario_inicial=t0)

        self.conn.execute("""
            INSERT INTO rotas (at_id, data, fase, base_lat, base_lon, regiao, versao)
            VALUES ('AT-CRONO-01', '2026-11-15', 'PREPARACAO', ?, ?, 'lago-sul', 1)
        """, (BASE_GENERICA_LAT, BASE_GENERICA_LON))
        for idx in range(1, 8):
            self.conn.execute("""
                INSERT INTO paradas (id, at_id, ordem, lat, lon, endereco, quadra, is_comercio, status, duracao_segundos)
                VALUES (?, 'AT-CRONO-01', ?, ?, ?, ?, 'QI 11', 0, 'pendente', 90.0)
            """, (idx, idx, -15.835 - idx * 0.001, -47.850, f"SHIS QI 11 Conj {idx}"))
            self.conn.execute("""
                INSERT INTO pacotes (spx_tn, at_id, parada_id, endereco_original, status)
                VALUES (?, 'AT-CRONO-01', ?, ?, 'pendente')
            """, (f"BR00000000060{idx}A", idx, f"SHIS QI 11 Conj {idx}"))
        self.conn.commit()

        # 1. Dá largada (entra em EM_ROTA, mas cronômetro aguarda Play explícito)
        dar_largada(self.conn, "AT-CRONO-01")
        est0 = obter_estado_completo(self.conn, self.config)
        self.assertFalse(est0["previsao"]["disponivel"])
        self.assertFalse(est0["previsao"]["cronometro_ativo"])
        self.assertFalse(est0["previsao"]["cronometro_iniciado"])
        self.assertEqual(est0["previsao"]["mensagem"], "Aguardando ▶ Iniciar")

        # 2. Motorista na base às 08:35 marca ocorrências (insucesso) durante triagem
        ativar_simulacao(fator=1.0, horario_inicial=t0 + timedelta(minutes=5))
        for pid in (1, 2):
            marcar_insucesso_parada(self.conn, self.config, pid, "Fora da rota")

        # 3. Às 09:30 sai da base e aperta ▶ Play via API
        t_play = datetime(2026, 11, 15, 9, 30, 0)
        ativar_simulacao(fator=1.0, horario_inicial=t_play)
        with patch("app.servidor.carregar_config", return_value=self.config):
            code, est_play = chamar_api(app, "POST", "/api/rota/cronometro/play")
        self.assertEqual(code, 200)
        self.assertTrue(est_play["previsao"]["cronometro_ativo"])
        self.assertTrue(est_play["previsao"]["cronometro_iniciado"])
        self.assertEqual(est_play["previsao"]["mensagem"], "Calculando ritmo (0/4)")

        # 4. Faz 4 entregas na rua entre 09:35 e 09:50 (5 min cada -> 12/h)
        for offset_min, pid in [(5, 3), (10, 4), (15, 5), (20, 6)]:
            ativar_simulacao(fator=1.0, horario_inicial=t_play + timedelta(minutes=offset_min))
            concluir_parada(self.conn, self.config, pid)

        est_4 = obter_estado_completo(self.conn, self.config)
        self.assertTrue(est_4["previsao"]["disponivel"])
        self.assertGreater(est_4["previsao"]["ritmo_paradas_hora"], 8.0)
        ritmo_antes_pausa = est_4["previsao"]["ritmo_paradas_hora"]

        # 5. Pausa às 09:50 por 2 horas -> ritmo ativo NÃO pode cair
        with patch("app.servidor.carregar_config", return_value=self.config):
            code_p, est_pausa = chamar_api(app, "POST", "/api/rota/cronometro/pause")
        self.assertEqual(code_p, 200)
        self.assertFalse(est_pausa["previsao"]["cronometro_ativo"])

        ativar_simulacao(fator=1.0, horario_inicial=t_play + timedelta(minutes=140))
        est_pos_almoco = obter_estado_completo(self.conn, self.config)
        self.assertFalse(est_pos_almoco["previsao"]["cronometro_ativo"])
        self.assertEqual(est_pos_almoco["previsao"]["ritmo_paradas_hora"], ritmo_antes_pausa)
        self.assertGreaterEqual(est_pos_almoco["previsao"]["tempo_pausa_min"], 119)

        # 6. Retoma via Play -> pausa é contabilizada e tempo ativo continua de 20 min
        with patch("app.servidor.carregar_config", return_value=self.config):
            code_r, est_ret = chamar_api(app, "POST", "/api/rota/cronometro/play")
        self.assertEqual(code_r, 200)
        self.assertTrue(est_ret["previsao"]["cronometro_ativo"])
        self.assertEqual(est_ret["previsao"]["tempo_decorrido_min"], 20)

    def test_stop_shopee_persistido_e_exposto_sem_none(self):
        res = importar_planilha_para_db(
            fixture_path("rota_padrao.xlsx"),
            self.conn,
            self.config,
        )
        self.assertGreater(res["total_paradas"], 0)
        est = obter_estado_completo(self.conn, self.config)

        # Pacote sintético BR000000000005A: Sequence=5, Stop=4
        parada_4 = next(
            p for p in est["paradas"]
            if any(pct["spx_tn"] == "BR000000000005A" for pct in p["pacotes"])
        )
        self.assertEqual(parada_4["stop_shopee"], "4")
        pct_4 = next(pct for pct in parada_4["pacotes"] if pct["spx_tn"] == "BR000000000005A")
        self.assertEqual(pct_4["stop_shopee"], "4")

        # Nenhum campo stop_shopee deve virar literal "None" (incluindo BR000000000015A sem Stop)
        for p in est["paradas"]:
            self.assertNotEqual(p.get("stop_shopee"), "None")
            for pct in p["pacotes"]:
                self.assertNotEqual(pct.get("stop_shopee"), "None")

    def test_reativar_pacote_individual_e_limpar_motivo_parada(self):
        self.conn.execute("""
            INSERT INTO rotas (at_id, data, fase, base_lat, base_lon, regiao, versao)
            VALUES ('AT-REAT-01', '2026-11-15', 'EM_ROTA', ?, ?, 'lago-sul', 1)
        """, (BASE_GENERICA_LAT, BASE_GENERICA_LON))
        self.conn.execute("""
            INSERT INTO paradas (id, at_id, ordem, lat, lon, endereco, quadra, is_comercio, status, stop_shopee)
            VALUES (10, 'AT-REAT-01', 1, -15.835, -47.850, 'SHIS QI 11 Conj 1', 'QI 11', 0, 'pendente', '7')
        """)
        self.conn.execute("""
            INSERT INTO pacotes (spx_tn, at_id, parada_id, endereco_original, stop_shopee, status)
            VALUES ('BR000000000701A', 'AT-REAT-01', 10, 'SHIS QI 11 Conj 1', '7', 'pendente')
        """)
        self.conn.commit()

        atualizar_status_pacote(self.conn, self.config, "BR000000000701A", "entregue")
        p_ent = self.conn.execute("SELECT status FROM paradas WHERE id = 10").fetchone()
        self.assertEqual(p_ent["status"], "concluida")

        atualizar_status_pacote(self.conn, self.config, "BR000000000701A", "pendente")
        p_pend = self.conn.execute("SELECT status, concluida_em, motivo_insucesso FROM paradas WHERE id = 10").fetchone()
        self.assertEqual(p_pend["status"], "pendente")
        self.assertIsNone(p_pend["concluida_em"])
        self.assertIsNone(p_pend["motivo_insucesso"])

        atualizar_status_pacote(self.conn, self.config, "BR000000000701A", "insucesso", "Ausente")
        p_ins = self.conn.execute("SELECT status, motivo_insucesso FROM paradas WHERE id = 10").fetchone()
        self.assertEqual(p_ins["status"], "insucesso")
        self.assertEqual(p_ins["motivo_insucesso"], "Ausente")

        atualizar_status_pacote(self.conn, self.config, "BR000000000701A", "pendente")
        p_limpa = self.conn.execute("SELECT status, motivo_insucesso FROM paradas WHERE id = 10").fetchone()
        self.assertEqual(p_limpa["status"], "pendente")
        self.assertIsNone(p_limpa["motivo_insucesso"])

        desfazer_ultima_acao(self.conn, self.config)
        p_undo = self.conn.execute("SELECT status, motivo_insucesso FROM paradas WHERE id = 10").fetchone()
        self.assertEqual(p_undo["status"], "insucesso")
        self.assertEqual(p_undo["motivo_insucesso"], "Ausente")

    def test_ql32_conjunto_1_villages_e_normalizacao_quadra(self):
        # 1. Conjunto 01 deslocado na outra ponta do condomínio -> corrige para via do Conjunto 01
        lat, lon, nota = refinar_coordenada_malha_local(
            "Quadra SHDB QL 32 Conjunto 1, 25, Casa 25 - conjunto 01",
            -15.8000, -47.8120
        )
        self.assertIsNotNone(nota)
        self.assertAlmostEqual(lat, -15.802567, places=3)
        self.assertAlmostEqual(lon, -47.805025, places=3)

        # 2. Conjunto 10 deslocado -> corrige para via do Conjunto 10
        lat10, lon10, nota10 = refinar_coordenada_malha_local(
            "Quadra SHDB QL 32 Conjunto 10, 08, Condomínio Villages Alvorada",
            -15.8020, -47.8058
        )
        self.assertIsNotNone(nota10)
        self.assertAlmostEqual(lat10, -15.802423, places=3)
        self.assertAlmostEqual(lon10, -47.810771, places=3)

        # 3. Conjunto 17 Casa 01 próximo à faixa de casas 16..20: NÃO deve puxar falsamente
        _, _, nota17 = refinar_coordenada_malha_local(
            "SHDB QL 32 Conjunto 17 Casa 01, 01",
            -15.802300, -47.811300
        )
        self.assertIsNone(nota17)

        # 4. Normalização de zeros à esquerda e Villages Alvorada em extrair_quadra
        self.assertEqual(extrair_quadra("SHIS QI 09 Conjunto 1"), "QI 9")
        self.assertEqual(extrair_quadra("SHIS QI 9 Conjunto 2"), "QI 9")
        self.assertEqual(extrair_quadra("Condomínio Villages Alvorada, 13"), "QL 32")

    def test_mover_pino_persiste_em_memoria_e_reaplica_na_importacao(self):
        self.conn.execute("""
            INSERT INTO rotas (at_id, data, fase, base_lat, base_lon, regiao, versao)
            VALUES ('AT-PINO-01', '2026-11-15', 'EM_ROTA', ?, ?, 'lago-sul', 1)
        """, (BASE_GENERICA_LAT, BASE_GENERICA_LON))
        end_teste = "Quadra SHDB QL 32 Conjunto 17 Casa 1, 01"
        self.conn.execute("""
            INSERT INTO paradas (id, at_id, ordem, lat, lon, endereco, quadra, is_comercio, status, suspeito, alerta_inconsistencia)
            VALUES (55, 'AT-PINO-01', 1, -15.810, -47.820, ?, 'QL 32', 0, 'pendente', 1, 'Pin deslocado')
        """, (end_teste,))
        self.conn.execute("""
            INSERT INTO pacotes (spx_tn, at_id, parada_id, endereco_original, status, suspeito, alerta_inconsistencia)
            VALUES ('BR000000000710A', 'AT-PINO-01', 55, ?, 'pendente', 1, 'Pin deslocado')
        """, (end_teste,))
        self.conn.commit()

        with patch("app.servidor.carregar_config", return_value=self.config):
            code_bad, _ = chamar_api(app, "POST", "/api/parada/55/coordenada", {"lat": 120.0, "lon": -47.8})
            self.assertEqual(code_bad, 400)

            nova_lat, nova_lon = -15.802350, -47.811350
            code_ok, est = chamar_api(app, "POST", "/api/parada/55/coordenada", {"lat": nova_lat, "lon": nova_lon, "salvar_memoria": True})

        self.assertEqual(code_ok, 200)
        p_atual = next(p for p in est["paradas"] if p["id"] == 55)
        self.assertAlmostEqual(p_atual["lat"], nova_lat, places=5)
        self.assertAlmostEqual(p_atual["lon"], nova_lon, places=5)
        self.assertEqual(p_atual["suspeito"], 0)

        chave = normalizar_chave_endereco(end_teste)
        row_mem = self.conn.execute("SELECT lat, lon FROM enderecos_corrigidos WHERE chave_endereco = ?", (chave,)).fetchone()
        self.assertIsNotNone(row_mem)
        self.assertAlmostEqual(row_mem["lat"], nova_lat, places=5)

        # Salva pino para um endereço da planilha sintética e verifica reaplicação automática
        end_planilha = "SHDB QL 32 Conjunto 17 Casa 1, 01"
        chave_p = normalizar_chave_endereco(end_planilha)
        lat_custom, lon_custom = -15.803100, -47.810200
        self.conn.execute("""
            INSERT OR REPLACE INTO enderecos_corrigidos (chave_endereco, endereco_exemplo, lat, lon, atualizado_em)
            VALUES (?, ?, ?, ?, '2026-01-01T12:00:00')
        """, (chave_p, end_planilha, lat_custom, lon_custom))
        self.conn.commit()

        res_imp = importar_planilha_para_db(
            fixture_path("rota_padrao.xlsx"),
            self.conn,
            self.config,
        )
        p_reimp = self.conn.execute("""
            SELECT lat, lon FROM paradas WHERE at_id = ? AND endereco = ?
        """, (res_imp["at_id"], end_planilha)).fetchone()
        self.assertIsNotNone(p_reimp)
        self.assertAlmostEqual(p_reimp["lat"], lat_custom, places=5)
        self.assertAlmostEqual(p_reimp["lon"], lon_custom, places=5)

    def test_frontend_contem_correcoes_ui_feedback(self):
        with open("static/index.html", encoding="utf-8") as f:
            html = f.read()
        with open("static/app.js", encoding="utf-8") as f:
            js = f.read()

        self.assertIn("id=\"btn-cronometro-toggle\"", html)
        self.assertIn("id=\"btn-cronometro-infos\"", html)
        self.assertIn("id=\"input-busca-lista\"", html)
        self.assertNotIn("id=\"input-busca-lista\" placeholder=\"Buscar por endereço ou SPX...\" style=\"flex: 1; padding: 12px; background: var(--bg-card); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); color: #fff;\"", html)
        self.assertIn("getElementById('input-busca-lista')?.addEventListener('input'", js)
        self.assertIn("Parada Shopee:", html)
        self.assertIn("Parada Shopee: ${stopShopeeParada}", js)
        self.assertIn("p.stop_shopee", js)
        self.assertIn("↺ Reativar", js)
        self.assertIn("pct.status !== 'pendente'", js)
        self.assertIn("id=\"det-btn-mover-pino\"", html)
        self.assertIn("id=\"barra-ajuste-pino\"", html)
        self.assertIn("id=\"chk-reotimizar-pino\"", html)
        self.assertNotIn("color: #fff;\">", html)

    def test_regressoes_cronometro_concluido_undo_travada_e_api(self):
        t_ini = datetime(2026, 11, 15, 10, 0, 0)
        ativar_simulacao(fator=1.0, horario_inicial=t_ini + timedelta(minutes=35))
        res_fim = calcular_ritmo_e_eta(
            [{"id": 1, "status": "concluida", "total_pacotes": 1}],
            t_ini.strftime("%Y-%m-%dT%H:%M:%S"),
            tempo_pausa_segundos=300.0,
            cronometro_ativo=True,
            cronometro_inicio_em=t_ini.strftime("%Y-%m-%dT%H:%M:%S"),
            cronometro_ultimo_play_em=(t_ini + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S"),
            tempo_ativo_acumulado_s=0.0,
        )
        self.assertEqual(res_fim["status"], "concluido")
        self.assertEqual(res_fim["tempo_decorrido_min"], 30)
        self.assertEqual(res_fim["tempo_pausa_min"], 5)

        self.conn.execute("""
            INSERT INTO rotas (at_id, data, fase, base_lat, base_lon, regiao, versao)
            VALUES ('AT-VAL-01', '2026-11-15', 'EM_ROTA', ?, ?, 'lago-sul', 1)
        """, (BASE_GENERICA_LAT, BASE_GENERICA_LON))
        self.conn.execute("""
            INSERT INTO paradas (id, at_id, ordem, lat, lon, endereco, quadra, is_comercio, status, duracao_segundos)
            VALUES (90, 'AT-VAL-01', 1, -15.835, -47.850, 'SHIS QI 11 Conj 1', 'QI 11', 0, 'pendente', 999.0)
        """)
        self.conn.execute("""
            INSERT INTO pacotes (spx_tn, at_id, parada_id, endereco_original, status)
            VALUES ('BR000000000720A', 'AT-VAL-01', 90, 'SHIS QI 11 Conj 1', 'pendente'),
                   ('BR000000000721A', 'AT-VAL-01', 90, 'SHIS QI 11 Conj 1', 'pendente')
        """)
        self.conn.commit()

        with patch("app.servidor.carregar_config", return_value=self.config):
            code_inv, _ = chamar_api(app, "POST", "/api/pacote/BR000000000720A/status", {"status": "invalido"})
            code_trav, _ = chamar_api(app, "GET", "/api/mapa/..%2F..%2Fetc/vias")

        self.assertEqual(code_inv, 400)
        self.assertEqual(code_trav, 400)

        atualizar_status_pacote(self.conn, self.config, "BR000000000720A", "entregue")
        res_ins = marcar_insucesso_parada(self.conn, self.config, 90, "Cliente ausente")
        self.assertEqual(res_ins["status"], "concluida")

        atualizar_coordenada_parada(self.conn, self.config, 90, -15.836, -47.851, salvar_memoria=False, reotimizar=False)
        p90 = self.conn.execute("SELECT duracao_segundos FROM paradas WHERE id = 90").fetchone()
        self.assertNotEqual(p90["duracao_segundos"], 999.0)
        self.assertGreater(p90["duracao_segundos"], 0.0)

        seq_trav = [
            {"id": 1, "lat": -15.836, "lon": -47.870, "quadra": "Q1", "travada": 0},
            {"id": 2, "lat": -15.810, "lon": -47.810, "quadra": "Q1", "travada": 1},
            {"id": 3, "lat": -15.835, "lon": -47.869, "quadra": "Q1", "travada": 0},
            {"id": 4, "lat": -15.809, "lon": -47.809, "quadra": "Q1", "travada": 0},
        ]
        otim_trav = otimizar_2opt(seq_trav, (BASE_GENERICA_LAT, BASE_GENERICA_LON), {})
        self.assertEqual(otim_trav[1]["id"], 2)

        self.conn.close()
        self.conn = None
        descartar_banco_teste()
        conn2 = get_db(modo_teste=True)
        try:
            tabelas = {r["name"] for r in conn2.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            self.assertIn("rotas", tabelas)
            self.assertIn("enderecos_corrigidos", tabelas)
        finally:
            conn2.close()


if __name__ == "__main__":
    unittest.main()

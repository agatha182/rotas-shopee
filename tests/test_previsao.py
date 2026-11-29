import unittest
from datetime import datetime, timedelta
from app.previsao import calcular_ritmo_e_eta

class TestPrevisaoETA(unittest.TestCase):
    def test_calculo_eta_com_paradas_simuladas(self):
        agora = datetime.now()
        inicio = agora - timedelta(minutes=60)

        # 10 paradas: 5 concluídas, 5 pendentes
        paradas = []
        for i in range(1, 6):
            paradas.append({
                "id": i,
                "status": "concluida",
                "concluida_em": (inicio + timedelta(minutes=i * 10)).strftime("%Y-%m-%dT%H:%M:%S"),
                "total_pacotes": 1,
                "duracao_segundos": 120.0
            })
        for i in range(6, 11):
            paradas.append({
                "id": i,
                "status": "pendente",
                "total_pacotes": 1,
                "duracao_segundos": 120.0,
                "is_comercio": False
            })

        res = calcular_ritmo_e_eta(paradas, inicio.strftime("%Y-%m-%dT%H:%M:%S"))

        self.assertEqual(res["paradas_concluidas"], 5)
        self.assertEqual(res["total_paradas"], 10)
        self.assertGreater(res["ritmo_paradas_hora"], 0)
        self.assertGreater(res["minutos_restantes"], 0)
        self.assertIn(":", res["eta_horario"])
        self.assertEqual(len(res["horarios_previstos"]), 5)

if __name__ == "__main__":
    unittest.main()

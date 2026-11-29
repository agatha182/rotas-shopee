import unittest
from app.comercio import avaliar_endereco


class TestComercioHeuristica(unittest.TestCase):
    def test_casos_sinteticos_lago_sul(self):
        casos = [
            ("Quadra SHIS QI 11 Bloco E, 10, Loja Exemplo", True),
            ("SHIS QI 9/11 Bloco B Sala 102, 102", True),
            ("Quadra SHIS QI 13 Bloco A, 20, Farmácia Modelo", True),
            ("Quadra SHIS QI 9 Bloco C, 1, Quiosque Central", True),
            ("Área Especial SHIS QI 15 Lote A, 10, Centro Médico Modelo", True),
            ("Quadra SHIS QL 10 Conjunto 2, 10, Perto do Supermercado Exemplo", False),
            ("Quadra SHIS QL 14, 10, Posto Gasolina QL 14", True),
            ("SHIS QL 12 Conjunto zero, Casa 10, Próximo ao posto de gasolina", False),
            ("SHIS QI 19 Conjunto 14 Casa 10, Conjunto em frente ao comércio", False),
            ("Quadra SHIS QI 17 Conjunto 4, 10", False),
            ("Quadra SHIS QL 10 Conjunto 7, 10, Casa e escritório", False),
        ]

        for endereco, esperado in casos:
            is_com, score, det = avaliar_endereco(endereco)
            self.assertEqual(
                is_com, esperado,
                f"Falha para endereço '{endereco}': obtido is_comercio={is_com} (score={score}), esperado={esperado}. Detalhes: {det}"
            )


if __name__ == "__main__":
    unittest.main()

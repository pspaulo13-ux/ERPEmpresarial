from decimal import Decimal

from django.test import TestCase

from .models import Categoria, Produto


class ProdutoModelTests(TestCase):
    def setUp(self):
        self.categoria = Categoria.objects.create(nome="Bebidas")

    def test_margem_lucro_e_estoque_baixo(self):
        produto = Produto.objects.create(
            nome="Refrigerante 2L",
            sku="BEB-001",
            categoria=self.categoria,
            unidade=Produto.UnidadeMedida.UNIDADE,
            preco_custo=Decimal("5.00"),
            preco_venda=Decimal("10.00"),
            estoque_atual=Decimal("4.000"),
            estoque_minimo=Decimal("5.000"),
        )

        self.assertEqual(str(produto), "BEB-001 - Refrigerante 2L")
        self.assertEqual(produto.margem_lucro, Decimal("50.00"))
        self.assertTrue(produto.estoque_baixo)

    def test_margem_lucro_com_preco_venda_zero(self):
        produto = Produto.objects.create(
            nome="Brinde",
            sku="BRD-001",
            preco_custo=Decimal("2.00"),
            preco_venda=Decimal("0.00"),
        )

        self.assertEqual(produto.margem_lucro, Decimal("0.00"))

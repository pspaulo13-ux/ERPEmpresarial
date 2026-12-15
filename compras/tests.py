from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from cadastros.models import Fornecedor
from estoque.models import MovimentacaoEstoque
from estoque.services import registrar_movimentacao
from produtos.models import Categoria, Produto

from .models import ItemNotaFiscalEntrada, NotaFiscalEntrada
from .services import cancelar_nota_fiscal, lancar_nota_fiscal

User = get_user_model()


class NotaFiscalEntradaTests(TestCase):
    def setUp(self):
        self.usuario = User.objects.create_superuser(
            username="comprador",
            email="comprador@example.com",
            password="senha-segura-123",
        )
        self.fornecedor = Fornecedor.objects.create(
            nome="Distribuidora Central LTDA",
            documento="12.345.678/0001-90",
        )
        self.categoria = Categoria.objects.create(nome="Mercearia")

    def test_lancar_nf_cadastra_produto_automaticamente_e_entra_no_estoque(self):
        nf = NotaFiscalEntrada.objects.create(
            fornecedor=self.fornecedor,
            numero="1001",
            serie="1",
            usuario=self.usuario,
        )
        item = ItemNotaFiscalEntrada.objects.create(
            nota_fiscal=nf,
            sku_produto="CAF-500",
            nome_produto="Café Torrado 500g",
            codigo_barras_produto="7891234567890",
            categoria_produto=self.categoria,
            unidade_produto=Produto.UnidadeMedida.PACOTE,
            quantidade=Decimal("20.000"),
            custo_unitario=Decimal("12.50"),
            preco_venda_sugerido=Decimal("18.90"),
        )

        lancar_nota_fiscal(nf, usuario=self.usuario)

        nf.refresh_from_db()
        item.refresh_from_db()
        produto = Produto.objects.get(sku="CAF-500")

        self.assertEqual(nf.status, NotaFiscalEntrada.StatusNota.LANCADA)
        self.assertIsNotNone(nf.data_entrada)
        self.assertEqual(item.produto, produto)
        self.assertTrue(item.produto_criado_automaticamente)
        self.assertEqual(produto.nome, "Café Torrado 500g")
        self.assertEqual(produto.codigo_barras, "7891234567890")
        self.assertEqual(produto.categoria, self.categoria)
        self.assertEqual(produto.fornecedor_padrao, self.fornecedor)
        self.assertEqual(produto.preco_custo, Decimal("12.50"))
        self.assertEqual(produto.preco_venda, Decimal("18.90"))
        self.assertEqual(produto.estoque_atual, Decimal("20.000"))

        mov = item.movimentacao_estoque
        self.assertIsNotNone(mov)
        self.assertEqual(mov.tipo, MovimentacaoEstoque.TipoMovimentacao.ENTRADA)
        self.assertEqual(mov.motivo, MovimentacaoEstoque.MotivoMovimentacao.COMPRA)
        self.assertEqual(mov.documento_referencia, "NF 1001/1")
        self.assertEqual(mov.saldo_anterior, Decimal("0.000"))
        self.assertEqual(mov.saldo_posterior, Decimal("20.000"))

    def test_lancar_nf_com_produto_existente_atualiza_custo_e_soma_estoque(self):
        produto = Produto.objects.create(
            nome="Óleo de Soja 900ml",
            sku="OLE-900",
            preco_custo=Decimal("5.00"),
            preco_venda=Decimal("8.00"),
            estoque_atual=Decimal("10.000"),
        )
        nf = NotaFiscalEntrada.objects.create(
            fornecedor=self.fornecedor,
            numero="1002",
            serie="1",
        )
        item = ItemNotaFiscalEntrada.objects.create(
            nota_fiscal=nf,
            produto=produto,
            quantidade=Decimal("15.000"),
            custo_unitario=Decimal("5.40"),
        )

        lancar_nota_fiscal(nf, usuario=self.usuario)

        produto.refresh_from_db()
        item.refresh_from_db()
        self.assertFalse(item.produto_criado_automaticamente)
        self.assertEqual(produto.preco_custo, Decimal("5.40"))
        self.assertEqual(produto.preco_venda, Decimal("8.00"))
        self.assertEqual(produto.estoque_atual, Decimal("25.000"))

    def test_cancelar_nf_lancada_estorna_estoque(self):
        nf = NotaFiscalEntrada.objects.create(
            fornecedor=self.fornecedor,
            numero="1003",
            serie="1",
        )
        ItemNotaFiscalEntrada.objects.create(
            nota_fiscal=nf,
            sku_produto="MAC-500",
            nome_produto="Macarrão 500g",
            quantidade=Decimal("12.000"),
            custo_unitario=Decimal("3.50"),
        )
        lancar_nota_fiscal(nf, usuario=self.usuario)
        produto = Produto.objects.get(sku="MAC-500")
        self.assertEqual(produto.estoque_atual, Decimal("12.000"))

        cancelar_nota_fiscal(nf, usuario=self.usuario)

        nf.refresh_from_db()
        produto.refresh_from_db()
        self.assertEqual(nf.status, NotaFiscalEntrada.StatusNota.CANCELADA)
        self.assertEqual(produto.estoque_atual, Decimal("0.000"))

    def test_cancelar_nf_falha_se_estoque_ja_consumido(self):
        nf = NotaFiscalEntrada.objects.create(
            fornecedor=self.fornecedor,
            numero="1004",
            serie="1",
        )
        ItemNotaFiscalEntrada.objects.create(
            nota_fiscal=nf,
            sku_produto="LEI-001",
            nome_produto="Leite 1L",
            quantidade=Decimal("10.000"),
            custo_unitario=Decimal("4.00"),
        )
        lancar_nota_fiscal(nf, usuario=self.usuario)
        produto = Produto.objects.get(sku="LEI-001")

        registrar_movimentacao(
            produto=produto,
            tipo=MovimentacaoEstoque.TipoMovimentacao.SAIDA,
            motivo=MovimentacaoEstoque.MotivoMovimentacao.VENDA,
            quantidade=Decimal("6.000"),
        )

        with self.assertRaises(ValidationError):
            cancelar_nota_fiscal(nf, usuario=self.usuario)

        nf.refresh_from_db()
        produto.refresh_from_db()
        self.assertEqual(nf.status, NotaFiscalEntrada.StatusNota.LANCADA)
        self.assertEqual(produto.estoque_atual, Decimal("4.000"))

    def test_interface_web_entrada_nf_cadastra_produto_e_cancela(self):
        self.client.force_login(self.usuario)
        response = self.client.post(
            reverse("compras:nova"),
            {
                "fornecedor": str(self.fornecedor.pk),
                "numero": "2050",
                "serie": "1",
                "chave_acesso": "",
                "data_emissao": "2026-12-14",
                "observacao": "Entrada via tela web",
                "acao": "lancar",
                "produto_id": [""],
                "sku_produto": ["BIS-001"],
                "nome_produto": ["Biscoito Integral"],
                "codigo_barras_produto": ["7890001112223"],
                "categoria_produto": [str(self.categoria.pk)],
                "unidade_produto": [Produto.UnidadeMedida.PACOTE],
                "preco_venda_sugerido": ["6.50"],
                "quantidade": ["30"],
                "custo_unitario": ["3.80"],
            },
        )
        self.assertEqual(response.status_code, 302)

        nf = NotaFiscalEntrada.objects.get(numero="2050")
        produto = Produto.objects.get(sku="BIS-001")
        self.assertEqual(nf.status, NotaFiscalEntrada.StatusNota.LANCADA)
        self.assertEqual(produto.estoque_atual, Decimal("30.000"))

        detalhe_resp = self.client.get(reverse("compras:detalhe", args=[nf.pk]))
        self.assertEqual(detalhe_resp.status_code, 200)
        self.assertContains(detalhe_resp, "Biscoito Integral")
        self.assertContains(detalhe_resp, "Produto cadastrado na NF")

        cancel_resp = self.client.post(reverse("compras:cancelar", args=[nf.pk]))
        self.assertEqual(cancel_resp.status_code, 302)
        produto.refresh_from_db()
        self.assertEqual(produto.estoque_atual, Decimal("0.000"))

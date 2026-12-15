from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from produtos.models import Categoria, Produto

from .models import MovimentacaoEstoque
from .services import estornar_movimentacao, registrar_movimentacao

User = get_user_model()


class MovimentacaoEstoqueTests(TestCase):
    def setUp(self):
        self.categoria = Categoria.objects.create(nome="Alimentos")
        self.produto = Produto.objects.create(
            nome="Arroz 5kg",
            sku="ALI-001",
            categoria=self.categoria,
            preco_custo=Decimal("20.00"),
            preco_venda=Decimal("28.00"),
            estoque_atual=Decimal("10.000"),
            estoque_minimo=Decimal("5.000"),
        )
        self.usuario = User.objects.create_superuser(
            username="admin_estoque",
            email="admin@example.com",
            password="senha-segura-123",
        )

    def test_entrada_atualiza_saldo_e_auditoria(self):
        mov = registrar_movimentacao(
            produto=self.produto,
            tipo=MovimentacaoEstoque.TipoMovimentacao.ENTRADA,
            motivo=MovimentacaoEstoque.MotivoMovimentacao.COMPRA,
            quantidade=Decimal("15.500"),
            custo_unitario=Decimal("19.50"),
            documento_referencia="NF-1234",
            usuario=self.usuario,
        )

        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque_atual, Decimal("25.500"))
        self.assertEqual(mov.saldo_anterior, Decimal("10.000"))
        self.assertEqual(mov.saldo_posterior, Decimal("25.500"))
        self.assertEqual(mov.variacao, Decimal("15.500"))
        self.assertFalse(mov.foi_estornada)

    def test_saida_subtrai_saldo(self):
        mov = registrar_movimentacao(
            produto=self.produto,
            tipo=MovimentacaoEstoque.TipoMovimentacao.SAIDA,
            motivo=MovimentacaoEstoque.MotivoMovimentacao.VENDA,
            quantidade=Decimal("4.000"),
            documento_referencia="PED-99",
            usuario=self.usuario,
        )

        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque_atual, Decimal("6.000"))
        self.assertEqual(mov.saldo_anterior, Decimal("10.000"))
        self.assertEqual(mov.saldo_posterior, Decimal("6.000"))
        self.assertEqual(mov.variacao, Decimal("-4.000"))

    def test_saida_bloqueia_estoque_negativo(self):
        with self.assertRaises(ValidationError):
            registrar_movimentacao(
                produto=self.produto,
                tipo=MovimentacaoEstoque.TipoMovimentacao.SAIDA,
                quantidade=Decimal("10.001"),
            )

        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque_atual, Decimal("10.000"))
        self.assertEqual(MovimentacaoEstoque.objects.count(), 0)

    def test_entrada_e_saida_exigem_quantidade_positiva(self):
        for tipo in (
            MovimentacaoEstoque.TipoMovimentacao.ENTRADA,
            MovimentacaoEstoque.TipoMovimentacao.SAIDA,
        ):
            with self.assertRaises(ValidationError):
                registrar_movimentacao(
                    produto=self.produto,
                    tipo=tipo,
                    quantidade=Decimal("0.000"),
                )

    def test_ajuste_define_novo_saldo_inclusive_zero(self):
        mov_sobe = registrar_movimentacao(
            produto=self.produto,
            tipo=MovimentacaoEstoque.TipoMovimentacao.AJUSTE,
            motivo=MovimentacaoEstoque.MotivoMovimentacao.INVENTARIO,
            quantidade=Decimal("18.000"),
        )
        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque_atual, Decimal("18.000"))
        self.assertEqual(mov_sobe.variacao, Decimal("8.000"))

        mov_zera = registrar_movimentacao(
            produto=self.produto,
            tipo=MovimentacaoEstoque.TipoMovimentacao.AJUSTE,
            motivo=MovimentacaoEstoque.MotivoMovimentacao.INVENTARIO,
            quantidade=Decimal("0.000"),
        )
        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque_atual, Decimal("0.000"))
        self.assertEqual(mov_zera.saldo_anterior, Decimal("18.000"))
        self.assertEqual(mov_zera.saldo_posterior, Decimal("0.000"))
        self.assertEqual(mov_zera.variacao, Decimal("-18.000"))

    def test_movimentacao_eh_imutavel_e_nao_pode_ser_excluida(self):
        mov = registrar_movimentacao(
            produto=self.produto,
            tipo=MovimentacaoEstoque.TipoMovimentacao.ENTRADA,
            quantidade=Decimal("5.000"),
        )

        mov.observacao = "Tentativa de edição"
        with self.assertRaises(ValidationError):
            mov.save()

        with self.assertRaises(ValidationError):
            mov.delete()

    def test_estornar_entrada_e_impedir_estorno_duplicado(self):
        entrada = registrar_movimentacao(
            produto=self.produto,
            tipo=MovimentacaoEstoque.TipoMovimentacao.ENTRADA,
            motivo=MovimentacaoEstoque.MotivoMovimentacao.COMPRA,
            quantidade=Decimal("5.000"),
            documento_referencia="NF-500",
        )

        estorno = estornar_movimentacao(entrada, usuario=self.usuario)

        self.produto.refresh_from_db()
        entrada.refresh_from_db()
        self.assertEqual(self.produto.estoque_atual, Decimal("10.000"))
        self.assertEqual(estorno.tipo, MovimentacaoEstoque.TipoMovimentacao.SAIDA)
        self.assertEqual(estorno.motivo, MovimentacaoEstoque.MotivoMovimentacao.ESTORNO)
        self.assertEqual(estorno.quantidade, Decimal("5.000"))
        self.assertEqual(estorno.movimentacao_origem, entrada)
        self.assertTrue(entrada.foi_estornada)

        with self.assertRaises(ValidationError):
            estornar_movimentacao(entrada, usuario=self.usuario)

        with self.assertRaises(ValidationError):
            estornar_movimentacao(estorno, usuario=self.usuario)

    def test_estornar_saida_e_ajuste(self):
        saida = registrar_movimentacao(
            produto=self.produto,
            tipo=MovimentacaoEstoque.TipoMovimentacao.SAIDA,
            quantidade=Decimal("3.000"),
        )
        estorno_saida = estornar_movimentacao(saida)
        self.produto.refresh_from_db()
        self.assertEqual(estorno_saida.tipo, MovimentacaoEstoque.TipoMovimentacao.ENTRADA)
        self.assertEqual(self.produto.estoque_atual, Decimal("10.000"))

        ajuste = registrar_movimentacao(
            produto=self.produto,
            tipo=MovimentacaoEstoque.TipoMovimentacao.AJUSTE,
            quantidade=Decimal("7.000"),
        )
        estorno_ajuste = estornar_movimentacao(ajuste)
        self.produto.refresh_from_db()
        self.assertEqual(estorno_ajuste.tipo, MovimentacaoEstoque.TipoMovimentacao.ENTRADA)
        self.assertEqual(estorno_ajuste.quantidade, Decimal("3.000"))
        self.assertEqual(self.produto.estoque_atual, Decimal("10.000"))

    def test_estornar_ajuste_sem_variacao_falha(self):
        ajuste_sem_efeito = registrar_movimentacao(
            produto=self.produto,
            tipo=MovimentacaoEstoque.TipoMovimentacao.AJUSTE,
            quantidade=Decimal("10.000"),
        )

        with self.assertRaises(ValidationError):
            estornar_movimentacao(ajuste_sem_efeito)

    def test_estornar_entrada_sem_saldo_disponivel_falha(self):
        entrada = registrar_movimentacao(
            produto=self.produto,
            tipo=MovimentacaoEstoque.TipoMovimentacao.ENTRADA,
            quantidade=Decimal("5.000"),
        )
        registrar_movimentacao(
            produto=self.produto,
            tipo=MovimentacaoEstoque.TipoMovimentacao.SAIDA,
            quantidade=Decimal("12.000"),
        )

        with self.assertRaises(ValidationError):
            estornar_movimentacao(entrada)

        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque_atual, Decimal("3.000"))
        self.assertFalse(entrada.foi_estornada)


class EstoqueAdminTests(TestCase):
    def setUp(self):
        self.usuario = User.objects.create_superuser(
            username="admin_ui",
            email="admin_ui@example.com",
            password="senha-segura-123",
        )
        self.client.force_login(self.usuario)
        self.produto_normal = Produto.objects.create(
            nome="Feijão 1kg",
            sku="ALI-002",
            estoque_atual=Decimal("20.000"),
            estoque_minimo=Decimal("5.000"),
        )
        self.produto_baixo = Produto.objects.create(
            nome="Açúcar 1kg",
            sku="ALI-003",
            estoque_atual=Decimal("2.000"),
            estoque_minimo=Decimal("5.000"),
        )

    def test_criar_movimentacao_e_estornar_pelo_admin(self):
        add_url = reverse("admin:estoque_movimentacaoestoque_add")
        response = self.client.post(
            add_url,
            {
                "produto": self.produto_normal.pk,
                "tipo": MovimentacaoEstoque.TipoMovimentacao.ENTRADA,
                "motivo": MovimentacaoEstoque.MotivoMovimentacao.COMPRA,
                "quantidade": "5.000",
                "custo_unitario": "7.50",
                "documento_referencia": "NF-77",
                "observacao": "Entrada via admin",
            },
        )
        self.assertEqual(response.status_code, 302)

        mov = MovimentacaoEstoque.objects.get()
        self.produto_normal.refresh_from_db()
        self.assertEqual(mov.usuario, self.usuario)
        self.assertEqual(self.produto_normal.estoque_atual, Decimal("25.000"))

        changelist_url = reverse("admin:estoque_movimentacaoestoque_changelist")
        list_response = self.client.get(changelist_url)
        self.assertEqual(list_response.status_code, 200)
        self.assertContains(list_response, "NF-77")

        action_response = self.client.post(
            changelist_url,
            {
                "action": "acao_estornar_movimentacoes",
                "_selected_action": [str(mov.pk)],
            },
        )
        self.assertEqual(action_response.status_code, 302)
        self.produto_normal.refresh_from_db()
        self.assertEqual(self.produto_normal.estoque_atual, Decimal("20.000"))
        self.assertEqual(MovimentacaoEstoque.objects.count(), 2)

    def test_filtro_estoque_baixo_no_admin_de_produtos(self):
        changelist_url = reverse("admin:produtos_produto_changelist")

        resp_sim = self.client.get(f"{changelist_url}?estoque_baixo=sim")
        self.assertEqual(resp_sim.status_code, 200)
        self.assertContains(resp_sim, "ALI-003")
        self.assertNotContains(resp_sim, "ALI-002")

        resp_nao = self.client.get(f"{changelist_url}?estoque_baixo=nao")
        self.assertEqual(resp_nao.status_code, 200)
        self.assertContains(resp_nao, "ALI-002")
        self.assertNotContains(resp_nao, "ALI-003")

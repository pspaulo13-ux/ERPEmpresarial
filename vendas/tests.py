from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from cadastros.models import Cliente, Fornecedor
from compras.models import ItemNotaFiscalEntrada, NotaFiscalEntrada
from compras.services import lancar_nota_fiscal
from estoque.models import MovimentacaoEstoque
from produtos.models import Produto

from .models import CaixaPDV, ItemVenda, MovimentoCaixaPDV, Venda
from .services import (
    calcular_resumo_caixa,
    cancelar_venda,
    finalizar_venda,
    registrar_movimento_caixa,
)

User = get_user_model()


class VendasIntegracaoEstoqueTests(TestCase):
    def setUp(self):
        self.usuario = User.objects.create_superuser(
            username="vendedor",
            email="vendedor@example.com",
            password="senha-segura-123",
        )
        self.cliente = Cliente.objects.create(nome="Maria Silva")
        self.fornecedor = Fornecedor.objects.create(nome="Atacadão Brasil")

    def test_fluxo_completo_nf_cadastra_produto_venda_baixa_e_cancelamento_estorna(self):
        # 1. Entrada de NF cadastra automaticamente o produto e alimenta o estoque
        nf = NotaFiscalEntrada.objects.create(
            fornecedor=self.fornecedor,
            numero="9001",
            serie="1",
            usuario=self.usuario,
        )
        ItemNotaFiscalEntrada.objects.create(
            nota_fiscal=nf,
            sku_produto="SAB-001",
            nome_produto="Sabão em Pó 1kg",
            quantidade=Decimal("10.000"),
            custo_unitario=Decimal("9.00"),
            preco_venda_sugerido=Decimal("14.50"),
        )
        lancar_nota_fiscal(nf, usuario=self.usuario)

        produto = Produto.objects.get(sku="SAB-001")
        self.assertEqual(produto.estoque_atual, Decimal("10.000"))

        # 2. Venda pela interface web (PDV) dá baixa automática no estoque
        self.client.force_login(self.usuario)
        resp = self.client.post(
            reverse("vendas:nova"),
            {
                "cliente": str(self.cliente.pk),
                "forma_pagamento": Venda.FormaPagamento.PIX,
                "desconto": "1.50",
                "observacao": "Venda balcão",
                "acao": "finalizar",
                "produto_id": [str(produto.pk)],
                "quantidade": ["3"],
                "preco_unitario": ["14.50"],
            },
        )
        self.assertEqual(resp.status_code, 302)

        venda = Venda.objects.get()
        produto.refresh_from_db()
        self.assertEqual(venda.status, Venda.StatusVenda.FINALIZADA)
        self.assertEqual(venda.valor_total, Decimal("42.00"))
        self.assertEqual(produto.estoque_atual, Decimal("7.000"))

        item = venda.itens.get()
        self.assertEqual(
            item.movimentacao_estoque.tipo,
            MovimentacaoEstoque.TipoMovimentacao.SAIDA,
        )
        self.assertEqual(
            item.movimentacao_estoque.motivo,
            MovimentacaoEstoque.MotivoMovimentacao.VENDA,
        )

        # 3. Cancelamento da venda pela interface devolve o produto ao estoque
        cancel_resp = self.client.post(reverse("vendas:cancelar", args=[venda.pk]))
        self.assertEqual(cancel_resp.status_code, 302)

        venda.refresh_from_db()
        produto.refresh_from_db()
        self.assertEqual(venda.status, Venda.StatusVenda.CANCELADA)
        self.assertEqual(produto.estoque_atual, Decimal("10.000"))

    def test_finalizar_venda_sem_estoque_faz_rollback_total(self):
        p1 = Produto.objects.create(
            nome="Detergente",
            sku="LIM-001",
            preco_venda=Decimal("3.00"),
            estoque_atual=Decimal("10.000"),
        )
        p2 = Produto.objects.create(
            nome="Esponja",
            sku="LIM-002",
            preco_venda=Decimal("2.00"),
            estoque_atual=Decimal("1.000"),
        )

        venda = Venda.objects.create(cliente=self.cliente, usuario=self.usuario)
        ItemVenda.objects.create(venda=venda, produto=p1, quantidade=Decimal("4.000"))
        ItemVenda.objects.create(venda=venda, produto=p2, quantidade=Decimal("5.000"))

        with self.assertRaises(ValidationError):
            finalizar_venda(venda, usuario=self.usuario)

        venda.refresh_from_db()
        p1.refresh_from_db()
        p2.refresh_from_db()
        self.assertEqual(venda.status, Venda.StatusVenda.ABERTA)
        self.assertEqual(p1.estoque_atual, Decimal("10.000"))
        self.assertEqual(p2.estoque_atual, Decimal("1.000"))
        self.assertEqual(MovimentacaoEstoque.objects.count(), 0)

    def test_desconto_maior_que_subtotal_bloqueia_finalizacao(self):
        produto = Produto.objects.create(
            nome="Água 500ml",
            sku="BEB-500",
            preco_venda=Decimal("2.50"),
            estoque_atual=Decimal("5.000"),
        )
        venda = Venda.objects.create(desconto=Decimal("10.00"))
        ItemVenda.objects.create(venda=venda, produto=produto, quantidade=Decimal("2.000"))

        with self.assertRaises(ValidationError):
            finalizar_venda(venda, usuario=self.usuario)

        produto.refresh_from_db()
        self.assertEqual(produto.estoque_atual, Decimal("5.000"))

    def test_interface_web_rascunho_finalizar_e_listagem(self):
        produto = Produto.objects.create(
            nome="Suco 1L",
            sku="BEB-100",
            preco_venda=Decimal("8.00"),
            estoque_atual=Decimal("12.000"),
        )
        self.client.force_login(self.usuario)

        resp = self.client.post(
            reverse("vendas:nova"),
            {
                "cliente": "",
                "forma_pagamento": Venda.FormaPagamento.DINHEIRO,
                "desconto": "0",
                "observacao": "",
                "acao": "rascunho",
                "produto_id": [str(produto.pk)],
                "quantidade": ["2"],
                "preco_unitario": ["8.00"],
            },
        )
        self.assertEqual(resp.status_code, 302)

        venda = Venda.objects.get()
        produto.refresh_from_db()
        self.assertEqual(venda.status, Venda.StatusVenda.ABERTA)
        self.assertEqual(produto.estoque_atual, Decimal("12.000"))

        fin_resp = self.client.post(reverse("vendas:finalizar", args=[venda.pk]))
        self.assertEqual(fin_resp.status_code, 302)

        venda.refresh_from_db()
        produto.refresh_from_db()
        self.assertEqual(venda.status, Venda.StatusVenda.FINALIZADA)
        self.assertEqual(produto.estoque_atual, Decimal("10.000"))

        lista_resp = self.client.get(reverse("vendas:lista"))
        self.assertEqual(lista_resp.status_code, 200)
        self.assertContains(lista_resp, f"#{venda.pk}")

    def test_pdv_exibe_busca_e_codigo_barras_para_leitor(self):
        Produto.objects.create(
            nome="Chocolate 90g",
            sku="DOC-090",
            codigo_barras="7891000315507",
            preco_venda=Decimal("7.50"),
            estoque_atual=Decimal("8.000"),
        )
        self.client.force_login(self.usuario)

        resp = self.client.get(reverse("vendas:nova"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="busca-produto"')
        self.assertContains(resp, "autofocus")
        self.assertContains(resp, "7891000315507")
        self.assertContains(resp, "DOC-090")
        self.assertContains(resp, "Chocolate 90g")

    def test_fechamento_caixa_pdv_com_pix_debito_credito_dinheiro_e_sangria(self):
        self.client.force_login(self.usuario)
        produto = Produto.objects.create(
            nome="Café Expresso",
            sku="CAF-01",
            preco_custo=Decimal("3.00"),
            preco_venda=Decimal("10.00"),
            estoque_atual=Decimal("100.000"),
        )

        # 1. Abre caixa com fundo de troco de R$ 100,00
        resp_ab = self.client.post(
            reverse("vendas:caixa"),
            {
                "acao": "abrir",
                "valor_abertura": "100.00",
                "observacao_abertura": "Turno dia",
            },
        )
        self.assertEqual(resp_ab.status_code, 302)
        caixa = CaixaPDV.objects.get()
        self.assertEqual(caixa.status, CaixaPDV.StatusCaixa.ABERTO)
        self.assertEqual(caixa.valor_abertura, Decimal("100.00"))

        # 2. Realiza vendas no PDV nas 4 modalidades (vinculadas automaticamente ao caixa aberto)
        for forma, qtd in (
            (Venda.FormaPagamento.DINHEIRO, "5"),  # R$ 50,00
            (Venda.FormaPagamento.PIX, "4"),       # R$ 40,00
            (Venda.FormaPagamento.DEBITO, "3"),    # R$ 30,00
            (Venda.FormaPagamento.CREDITO, "6"),   # R$ 60,00
        ):
            r = self.client.post(
                reverse("vendas:nova"),
                {
                    "cliente": "",
                    "forma_pagamento": forma,
                    "desconto": "0",
                    "observacao": "",
                    "acao": "finalizar",
                    "produto_id": [str(produto.pk)],
                    "quantidade": [qtd],
                    "preco_unitario": ["10.00"],
                },
            )
            self.assertEqual(r.status_code, 302)

        # 3. Registra suprimento (+20) e sangria (-70) -> Dinheiro esperado: 100 + 50 + 20 - 70 = R$ 100,00
        self.client.post(
            reverse("vendas:caixa"),
            {
                "acao": "movimento",
                "tipo": MovimentoCaixaPDV.TipoMovimento.SUPRIMENTO,
                "valor": "20.00",
                "motivo": "Troco extra",
            },
        )
        self.client.post(
            reverse("vendas:caixa"),
            {
                "acao": "movimento",
                "tipo": MovimentoCaixaPDV.TipoMovimento.SANGRIA,
                "valor": "70.00",
                "motivo": "Retirada para cofre",
            },
        )

        # Sangria acima do dinheiro disponível em gaveta (100,00) é bloqueada
        with self.assertRaises(ValidationError):
            registrar_movimento_caixa(
                caixa,
                tipo=MovimentoCaixaPDV.TipoMovimento.SANGRIA,
                valor=Decimal("105.00"),
                motivo="Acima do saldo",
                usuario=self.usuario,
            )

        resumo = calcular_resumo_caixa(caixa)
        self.assertEqual(resumo["esperado_dinheiro"], Decimal("100.00"))
        self.assertEqual(resumo["esperado_pix"], Decimal("40.00"))
        self.assertEqual(resumo["esperado_debito"], Decimal("30.00"))
        self.assertEqual(resumo["esperado_credito"], Decimal("60.00"))
        self.assertEqual(resumo["total_sangrias"], Decimal("70.00"))
        self.assertEqual(resumo["total_suprimentos"], Decimal("20.00"))

        # 4. Fecha o caixa informando R$ 98,00 em dinheiro (falta de -2,00) e demais batidos
        resp_fech = self.client.post(
            reverse("vendas:caixa"),
            {
                "acao": "fechar",
                "conferido_dinheiro": "98.00",
                "conferido_pix": "40.00",
                "conferido_debito": "30.00",
                "conferido_credito": "60.00",
                "observacao_fechamento": "Diferença de troco",
            },
        )
        self.assertEqual(resp_fech.status_code, 302)

        caixa.refresh_from_db()
        self.assertEqual(caixa.status, CaixaPDV.StatusCaixa.FECHADO)
        self.assertEqual(caixa.esperado_dinheiro, Decimal("100.00"))
        self.assertEqual(caixa.conferido_dinheiro, Decimal("98.00"))
        self.assertEqual(caixa.total_sangrias, Decimal("70.00"))
        self.assertEqual(caixa.diferenca_total, Decimal("-2.00"))

        detalhe_resp = self.client.get(reverse("vendas:detalhe_caixa", args=[caixa.pk]))
        self.assertEqual(detalhe_resp.status_code, 200)
        self.assertContains(detalhe_resp, "Retirada para cofre")
        self.assertContains(detalhe_resp, "Falta R$ -2,00")


class PdvOfflineHibridoEPerfilCaixaTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group

        self.admin = User.objects.create_superuser(
            username="admin_erp",
            email="admin@example.com",
            password="senha-segura-123",
        )
        self.gerente = User.objects.create_user(
            username="gerente_loja",
            email="gerente@example.com",
            password="senha-segura-123",
            is_staff=True,
        )
        self.operador_caixa = User.objects.create_user(
            username="caixa_01",
            email="caixa@example.com",
            password="senha-segura-123",
        )
        grupo_caixa = Group.objects.get(name="Caixa PDV")
        self.operador_caixa.groups.add(grupo_caixa)

        self.cliente = Cliente.objects.create(nome="João Cliente")
        self.produto = Produto.objects.create(
            nome="Arroz 5kg",
            sku="ARR-005",
            codigo_barras="7891111222233",
            preco_custo=Decimal("18.00"),
            preco_venda=Decimal("25.00"),
            estoque_atual=Decimal("10.000"),
        )

    def test_grupo_caixa_pdv_criado_automaticamente_e_restringe_modulos_e_cancelamento(self):
        self.client.force_login(self.operador_caixa)

        # Consegue acessar o PDV e não vê links de módulos administrativos no menu
        resp_pdv = self.client.get(reverse("vendas:nova"))
        self.assertEqual(resp_pdv.status_code, 200)
        self.assertContains(resp_pdv, "Caixa PDV")
        self.assertNotContains(resp_pdv, reverse("financeiro:contas_pagar"))
        self.assertNotContains(resp_pdv, reverse("compras:nova"))
        self.assertNotContains(resp_pdv, reverse("contabil:dre"))
        self.assertNotContains(resp_pdv, reverse("rh:funcionarios"))

        # Consegue abrir o caixa do PDV, fazer venda e ver detalhe
        resp_abrir = self.client.post(
            reverse("vendas:caixa"),
            {
                "acao": "abrir",
                "valor_abertura": "50.00",
                "observacao_abertura": "Abertura operador",
            },
        )
        self.assertEqual(resp_abrir.status_code, 302)
        self.assertEqual(CaixaPDV.objects.filter(status=CaixaPDV.StatusCaixa.ABERTO).count(), 1)

        resp_venda = self.client.post(
            reverse("vendas:nova"),
            {
                "cliente": str(self.cliente.pk),
                "forma_pagamento": Venda.FormaPagamento.DINHEIRO,
                "desconto": "0",
                "observacao": "",
                "acao": "finalizar",
                "produto_id": [str(self.produto.pk)],
                "quantidade": ["2"],
                "preco_unitario": ["25.00"],
            },
        )
        self.assertEqual(resp_venda.status_code, 302)
        venda = Venda.objects.get()
        self.assertEqual(venda.status, Venda.StatusVenda.FINALIZADA)

        # No detalhe da venda, o operador NÃO vê botão de cancelar
        resp_detalhe = self.client.get(reverse("vendas:detalhe", args=[venda.pk]))
        self.assertEqual(resp_detalhe.status_code, 200)
        self.assertNotContains(resp_detalhe, reverse("vendas:cancelar", args=[venda.pk]))

        # Tentativa direta de cancelar venda via POST é bloqueada
        resp_cancel = self.client.post(reverse("vendas:cancelar", args=[venda.pk]))
        self.assertEqual(resp_cancel.status_code, 302)
        venda.refresh_from_db()
        self.produto.refresh_from_db()
        self.assertEqual(venda.status, Venda.StatusVenda.FINALIZADA)
        self.assertEqual(self.produto.estoque_atual, Decimal("8.000"))

        # Rotas de outros módulos e lista geral de vendas são bloqueadas e redirecionam ao PDV
        for url in (
            reverse("vendas:lista"),
            reverse("financeiro:contas_pagar"),
            reverse("financeiro:relatorio_diario"),
            reverse("compras:lista"),
            reverse("contabil:dre"),
            reverse("rh:funcionarios"),
            reverse("admin:index"),
        ):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302, f"URL deveria bloquear Caixa PDV: {url}")
            self.assertEqual(r.url, reverse("vendas:nova"))

        # Requisição JSON para rota bloqueada retorna 403
        r_json = self.client.get(
            reverse("financeiro:contas_pagar"),
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(r_json.status_code, 403)

        # Gerente (is_staff) consegue cancelar normalmente e estorna o estoque
        self.client.force_login(self.gerente)
        resp_det_gerente = self.client.get(reverse("vendas:detalhe", args=[venda.pk]))
        self.assertContains(resp_det_gerente, reverse("vendas:cancelar", args=[venda.pk]))
        resp_cancel_gerente = self.client.post(reverse("vendas:cancelar", args=[venda.pk]))
        self.assertEqual(resp_cancel_gerente.status_code, 302)
        venda.refresh_from_db()
        self.produto.refresh_from_db()
        self.assertEqual(venda.status, Venda.StatusVenda.CANCELADA)
        self.assertEqual(self.produto.estoque_atual, Decimal("10.000"))

    def test_api_catalogo_atualiza_versao_ao_alterar_preco_e_ping_detecta_sessao(self):
        # Deslogado: ping e catálogo retornam 401 JSON (sem redirecionar para HTML)
        r_ping_anon = self.client.get(reverse("vendas:pdv_ping"))
        self.assertEqual(r_ping_anon.status_code, 401)
        self.assertFalse(r_ping_anon.json()["autenticado"])

        r_cat_anon = self.client.get(reverse("vendas:pdv_catalogo"))
        self.assertEqual(r_cat_anon.status_code, 401)

        # Logado como operador de caixa
        self.client.force_login(self.operador_caixa)
        r_ping = self.client.get(reverse("vendas:pdv_ping"))
        self.assertEqual(r_ping.status_code, 200)
        self.assertTrue(r_ping.json()["autenticado"])

        r_cat1 = self.client.get(reverse("vendas:pdv_catalogo"))
        self.assertEqual(r_cat1.status_code, 200)
        dados1 = r_cat1.json()
        self.assertEqual(dados1["produtos"][0]["preco_venda"], "25.00")
        versao1 = dados1["versao_catalogo"]

        # Alteração de preço no produto muda imediatamente a versão e o preço retornado
        self.produto.preco_venda = Decimal("29.90")
        self.produto.save(update_fields=["preco_venda", "atualizado_em"])

        r_cat2 = self.client.get(reverse("vendas:pdv_catalogo"))
        dados2 = r_cat2.json()
        self.assertEqual(dados2["produtos"][0]["preco_venda"], "29.90")
        self.assertNotEqual(dados2["versao_catalogo"], versao1)

    def test_sincronizacao_offline_idempotente_com_conflito_isolado_e_preco_praticado(self):
        import json

        self.client.force_login(self.operador_caixa)
        # Abre caixa para garantir vínculo automático na sincronização
        self.client.post(
            reverse("vendas:caixa"),
            {"acao": "abrir", "valor_abertura": "100.00"},
        )
        caixa = CaixaPDV.objects.get()

        # Preço mudou no servidor enquanto o caixa estava offline (de 25.00 para 30.00)
        self.produto.preco_venda = Decimal("30.00")
        self.produto.save(update_fields=["preco_venda"])

        lote = {
            "vendas": [
                {
                    "codigo_offline": "uuid-venda-offline-001",
                    "criado_offline_em": "2026-12-26T10:15:00-03:00",
                    "acao": "finalizar",
                    "cliente_id": self.cliente.pk,
                    "forma_pagamento": Venda.FormaPagamento.PIX,
                    "desconto": "2.00",
                    "observacao": "Venda feita sem internet",
                    "itens": [
                        {
                            "produto_id": self.produto.pk,
                            "quantidade": 4,
                            "preco_unitario": "25.00",
                        }
                    ],
                },
                {
                    # Estoque restante será 6, então 9 unidades gerará conflito de estoque
                    "codigo_offline": "uuid-venda-offline-002",
                    "criado_offline_em": "2026-12-26T10:20:00-03:00",
                    "acao": "finalizar",
                    "cliente_id": None,
                    "forma_pagamento": Venda.FormaPagamento.DINHEIRO,
                    "desconto": "0.00",
                    "observacao": "Venda com conflito",
                    "itens": [
                        {
                            "produto_id": self.produto.pk,
                            "quantidade": 9,
                            "preco_unitario": "25.00",
                        }
                    ],
                },
            ]
        }

        resp = self.client.post(
            reverse("vendas:pdv_sincronizar"),
            data=json.dumps(lote),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["sincronizadas"], 1)
        self.assertEqual(body["erros"], 1)

        res1, res2 = body["resultados"]
        self.assertTrue(res1["ok"])
        self.assertFalse(res1["duplicada"])
        # Respeitou o preço offline de R$ 25,00 (4 * 25 - 2 = 98,00)
        self.assertEqual(res1["valor_total"], "98.00")

        self.assertFalse(res2["ok"])
        self.assertEqual(res2["tipo_erro"], "estoque")

        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque_atual, Decimal("6.000"))

        venda1 = Venda.objects.get(codigo_offline="uuid-venda-offline-001")
        self.assertEqual(venda1.caixa_id, caixa.pk)
        self.assertIsNotNone(venda1.criado_offline_em)

        # Reenviar a mesma venda já sincronizada NÃO duplica nem baixa estoque de novo
        resp_dup = self.client.post(
            reverse("vendas:pdv_sincronizar"),
            data=json.dumps({"vendas": [lote["vendas"][0]]}),
            content_type="application/json",
        )
        self.assertEqual(resp_dup.status_code, 200)
        res_dup = resp_dup.json()["resultados"][0]
        self.assertTrue(res_dup["ok"])
        self.assertTrue(res_dup["duplicada"])
        self.assertEqual(res_dup["venda_id"], venda1.pk)
        self.assertEqual(Venda.objects.count(), 1)
        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque_atual, Decimal("6.000"))

        # Reenviar a venda com conflito como rascunho ("Salvar em aberto") funciona
        venda_conflito_rascunho = dict(lote["vendas"][1], acao="rascunho")
        resp_rasc = self.client.post(
            reverse("vendas:pdv_sincronizar"),
            data=json.dumps({"vendas": [venda_conflito_rascunho]}),
            content_type="application/json",
        )
        self.assertEqual(resp_rasc.status_code, 200)
        res_rasc = resp_rasc.json()["resultados"][0]
        self.assertTrue(res_rasc["ok"])
        self.assertEqual(res_rasc["status"], Venda.StatusVenda.ABERTA)
        self.assertEqual(Venda.objects.count(), 2)

    def test_arquivos_pwa_do_pdv_disponiveis(self):
        self.client.force_login(self.operador_caixa)
        r_manifest = self.client.get(reverse("vendas:pdv_manifest"))
        self.assertEqual(r_manifest.status_code, 200)
        self.assertIn("application/manifest+json", r_manifest["Content-Type"])
        self.assertEqual(r_manifest.json()["start_url"], reverse("vendas:nova"))

        r_icon = self.client.get(reverse("vendas:pdv_icon"))
        self.assertEqual(r_icon.status_code, 200)
        self.assertIn("image/svg+xml", r_icon["Content-Type"])

        r_sw = self.client.get(reverse("vendas:pdv_sw"))
        self.assertEqual(r_sw.status_code, 200)
        self.assertIn("application/javascript", r_sw["Content-Type"])
        self.assertEqual(r_sw["Service-Worker-Allowed"], reverse("vendas:lista"))


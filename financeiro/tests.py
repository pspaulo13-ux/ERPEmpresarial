from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from cadastros.models import Cliente, Fornecedor
from compras.models import ItemNotaFiscalEntrada, NotaFiscalEntrada
from compras.services import cancelar_nota_fiscal, lancar_nota_fiscal
from contabil.services import (
    COD_DESPESAS_FINANCIAMENTOS,
    gerar_dre,
    gerar_dre_anual,
    gerar_dre_mensal,
    obter_conta,
)
from estoque.models import MovimentacaoEstoque
from produtos.models import Produto
from vendas.models import ItemVenda, Venda
from vendas.services import finalizar_venda

from .models import ContaBancaria, ContaPagar, ContaReceber, MovimentoBancario
from .services import gerar_relatorio_recebimentos

User = get_user_model()


class FinanceiroComprasIntegracaoTests(TestCase):
    def setUp(self):
        self.usuario = User.objects.create_superuser(
            username="financeiro_admin",
            email="fin@example.com",
            password="senha-segura-123",
        )
        self.fornecedor = Fornecedor.objects.create(
            nome="Fornecedor Atacado SA",
            documento="11.222.333/0001-44",
        )
        self.client.force_login(self.usuario)

    def test_nf_compra_a_prazo_alimenta_estoque_e_gera_parcelas_exatas(self):
        vencimento = date(2027, 1, 15)
        nf = NotaFiscalEntrada.objects.create(
            tipo_nota=NotaFiscalEntrada.TipoNota.COM_ESTOQUE,
            fornecedor=self.fornecedor,
            numero="3001",
            serie="1",
            condicao_pagamento=NotaFiscalEntrada.CondicaoPagamento.A_PRAZO,
            forma_pagamento=ContaPagar.FormaPagamento.BOLETO,
            quantidade_parcelas=3,
            primeiro_vencimento=vencimento,
            intervalo_dias=30,
            usuario=self.usuario,
        )
        ItemNotaFiscalEntrada.objects.create(
            nota_fiscal=nf,
            sku_produto="FIN-001",
            nome_produto="Produto Parcelado",
            quantidade=Decimal("10.000"),
            custo_unitario=Decimal("10.00"),
        )

        lancar_nota_fiscal(nf, usuario=self.usuario)

        produto = Produto.objects.get(sku="FIN-001")
        self.assertEqual(produto.estoque_atual, Decimal("10.000"))

        contas = list(nf.contas_pagar.order_by("numero_parcela"))
        self.assertEqual(len(contas), 3)
        self.assertEqual(
            [c.valor for c in contas],
            [Decimal("33.34"), Decimal("33.33"), Decimal("33.33")],
        )
        self.assertEqual(sum(c.valor for c in contas), Decimal("100.00"))
        self.assertEqual(contas[0].data_vencimento, vencimento)
        self.assertEqual(contas[1].data_vencimento, vencimento + timedelta(days=30))
        self.assertEqual(contas[2].data_vencimento, vencimento + timedelta(days=60))
        self.assertTrue(all(c.status == ContaPagar.StatusConta.ABERTA for c in contas))
        self.assertTrue(all(not c.pago_a_vista for c in contas))

    def test_nf_compra_a_vista_alimenta_estoque_e_ja_mostra_pago_no_ato(self):
        resp = self.client.post(
            reverse("compras:nova"),
            {
                "tipo_nota": NotaFiscalEntrada.TipoNota.COM_ESTOQUE,
                "fornecedor": str(self.fornecedor.pk),
                "numero": "3002",
                "serie": "1",
                "chave_acesso": "",
                "data_emissao": "2026-12-14",
                "condicao_pagamento": NotaFiscalEntrada.CondicaoPagamento.A_VISTA,
                "forma_pagamento": ContaPagar.FormaPagamento.PIX,
                "quantidade_parcelas": "1",
                "intervalo_dias": "30",
                "observacao": "Pago via PIX na entrega",
                "acao": "lancar",
                "produto_id": [""],
                "sku_produto": ["AVS-001"],
                "nome_produto": ["Refrigerante Lata"],
                "codigo_barras_produto": ["7891112223334"],
                "categoria_produto": [""],
                "unidade_produto": [Produto.UnidadeMedida.UNIDADE],
                "preco_venda_sugerido": ["5.00"],
                "quantidade": ["24"],
                "custo_unitario": ["2.50"],
            },
        )
        self.assertEqual(resp.status_code, 302)

        nf = NotaFiscalEntrada.objects.get(numero="3002")
        produto = Produto.objects.get(sku="AVS-001")
        self.assertEqual(produto.estoque_atual, Decimal("24.000"))

        conta = nf.contas_pagar.get()
        self.assertEqual(conta.valor, Decimal("60.00"))
        self.assertEqual(conta.status, ContaPagar.StatusConta.PAGA)
        self.assertTrue(conta.pago_a_vista)
        self.assertIsNotNone(conta.data_pagamento)

        detalhe_resp = self.client.get(reverse("compras:detalhe", args=[nf.pk]))
        self.assertEqual(detalhe_resp.status_code, 200)
        self.assertContains(detalhe_resp, "Pago à vista (no ato)")

        lista_fin_resp = self.client.get(
            f"{reverse('financeiro:contas_pagar')}?filtro=a_vista"
        )
        self.assertEqual(lista_fin_resp.status_code, 200)
        self.assertContains(lista_fin_resp, "NF 3002/1")
        self.assertContains(lista_fin_resp, "Pago à vista (no ato)")

    def test_nota_avulsa_via_compras_nao_mexe_no_estoque_e_alimenta_financeiro(self):
        resp = self.client.post(
            reverse("compras:nova"),
            {
                "tipo_nota": NotaFiscalEntrada.TipoNota.AVULSA,
                "fornecedor": "",
                "numero": "AV-90",
                "serie": "1",
                "data_emissao": "2026-12-14",
                "descricao_avulsa": "Frete avulso de mercadoria",
                "valor_avulso": "185.00",
                "condicao_pagamento": NotaFiscalEntrada.CondicaoPagamento.A_VISTA,
                "forma_pagamento": ContaPagar.FormaPagamento.DINHEIRO,
                "quantidade_parcelas": "1",
                "intervalo_dias": "30",
                "observacao": "Pago no ato ao motorista",
                "acao": "lancar",
            },
        )
        self.assertEqual(resp.status_code, 302)

        nf = NotaFiscalEntrada.objects.get(numero="AV-90")
        self.assertEqual(nf.status, NotaFiscalEntrada.StatusNota.LANCADA)
        self.assertEqual(nf.valor_total, Decimal("185.00"))
        self.assertEqual(Produto.objects.count(), 0)
        self.assertEqual(MovimentacaoEstoque.objects.count(), 0)

        conta = nf.contas_pagar.get()
        self.assertEqual(conta.categoria, ContaPagar.CategoriaDespesa.NOTA_AVULSA)
        self.assertEqual(conta.status, ContaPagar.StatusConta.PAGA)
        self.assertTrue(conta.pago_a_vista)
        self.assertEqual(conta.valor, Decimal("185.00"))

        # Cancelar a NF avulsa cancela o lançamento no financeiro
        cancelar_nota_fiscal(nf, usuario=self.usuario)
        conta.refresh_from_db()
        self.assertEqual(conta.status, ContaPagar.StatusConta.CANCELADA)

    def test_lancar_nota_avulsa_no_financeiro_e_dar_baixa(self):
        resp = self.client.post(
            reverse("financeiro:nova_conta_pagar"),
            {
                "descricao": "Nota avulsa manutenção balança",
                "valor": "250.00",
                "fornecedor": str(self.fornecedor.pk),
                "documento_referencia": "REC-45",
                "categoria": ContaPagar.CategoriaDespesa.NOTA_AVULSA,
                "condicao_pagamento": "A_PRAZO",
                "forma_pagamento": ContaPagar.FormaPagamento.PIX,
                "data_emissao": "2026-12-14",
                "primeiro_vencimento": "2027-01-14",
                "quantidade_parcelas": "2",
                "intervalo_dias": "30",
                "observacao": "",
            },
        )
        self.assertEqual(resp.status_code, 302)

        contas = list(ContaPagar.objects.order_by("numero_parcela"))
        self.assertEqual(len(contas), 2)
        self.assertEqual(contas[0].valor, Decimal("125.00"))
        self.assertEqual(contas[0].status, ContaPagar.StatusConta.ABERTA)

        baixa_resp = self.client.post(
            reverse("financeiro:baixar_conta", args=[contas[0].pk])
        )
        self.assertEqual(baixa_resp.status_code, 302)

        contas[0].refresh_from_db()
        self.assertEqual(contas[0].status, ContaPagar.StatusConta.PAGA)
        self.assertIsNotNone(contas[0].data_pagamento)

    def test_programar_despesa_recorrente_luz_meses_a_frente_e_ajustar_valor_na_dre(self):
        resp = self.client.post(
            reverse("financeiro:nova_conta_pagar"),
            {
                "descricao": "Conta de Energia Elétrica (Luz)",
                "valor": "450.00",
                "fornecedor": "",
                "conta_contabil": "",
                "documento_referencia": "INST-987",
                "categoria": ContaPagar.CategoriaDespesa.ENERGIA,
                "condicao_pagamento": "RECORRENTE",
                "forma_pagamento": ContaPagar.FormaPagamento.BOLETO,
                "quantidade_meses": "4",
                "primeiro_vencimento": "2027-01-31",
                "data_pagamento_programado": "2027-01-28",
                "observacao": "Valor estimado mensal",
            },
        )
        self.assertEqual(resp.status_code, 302)

        contas = list(ContaPagar.objects.filter(recorrente=True).order_by("data_vencimento"))
        self.assertEqual(len(contas), 4)
        self.assertEqual(
            [c.data_vencimento for c in contas],
            [
                date(2027, 1, 31),
                date(2027, 2, 28),
                date(2027, 3, 31),
                date(2027, 4, 30),
            ],
        )
        self.assertEqual(
            [c.data_pagamento_programado for c in contas],
            [
                date(2027, 1, 28),
                date(2027, 2, 28),
                date(2027, 3, 28),
                date(2027, 4, 28),
            ],
        )

        # Cada mês aparece na DRE do respectivo mês e no consolidado anual
        dre_anual = gerar_dre_anual(2027)
        self.assertEqual(dre_anual["consolidado"]["despesas_operacionais"], Decimal("1800.00"))
        self.assertEqual(dre_anual["meses"][0]["despesas_operacionais"], Decimal("450.00"))
        self.assertEqual(dre_anual["meses"][1]["despesas_operacionais"], Decimal("450.00"))
        self.assertEqual(dre_anual["meses"][2]["despesas_operacionais"], Decimal("450.00"))
        self.assertEqual(dre_anual["meses"][3]["despesas_operacionais"], Decimal("450.00"))

        # Fatura real de Fevereiro chegou por R$ 489,50 -> ajusta e sincroniza DRE automaticamente
        conta_fev = contas[1]
        edit_resp = self.client.post(
            reverse("financeiro:editar_conta", args=[conta_fev.pk]),
            {
                "valor": "489.50",
                "data_vencimento": "2027-02-28",
                "data_pagamento_programado": "2027-02-25",
                "observacao": "Valor real da fatura de fevereiro",
            },
        )
        self.assertEqual(edit_resp.status_code, 302)

        conta_fev.refresh_from_db()
        self.assertEqual(conta_fev.valor, Decimal("489.50"))
        self.assertEqual(conta_fev.data_pagamento_programado, date(2027, 2, 25))

        dre_fev = gerar_dre_mensal(2027, 2)
        self.assertEqual(dre_fev["despesas_operacionais"], Decimal("489.50"))

        dre_anual_atualizada = gerar_dre_anual(2027)
        self.assertEqual(
            dre_anual_atualizada["consolidado"]["despesas_operacionais"],
            Decimal("1839.50"),
        )

        lista_rec = self.client.get(
            f"{reverse('financeiro:contas_pagar')}?filtro=recorrentes"
        )
        self.assertEqual(lista_rec.status_code, 200)
        self.assertContains(lista_rec, "Conta de Energia Elétrica (Luz) (02/2027)")
        self.assertContains(lista_rec, "25/02/2027")

    def test_pdv_alimenta_relatorio_diario_por_forma_pix_credito_debito_dinheiro(self):
        hoje = timezone.localdate()
        produto = Produto.objects.create(
            nome="Combo Lanche",
            sku="PDV-001",
            preco_custo=Decimal("10.00"),
            preco_venda=Decimal("25.00"),
            estoque_atual=Decimal("50.000"),
        )

        # Confirma as 4 opções no PDV
        pdv_resp = self.client.get(reverse("vendas:nova"))
        self.assertEqual(pdv_resp.status_code, 200)
        for opcao in ('data-pgto="PIX"', 'data-pgto="CREDITO"', 'data-pgto="DEBITO"', 'data-pgto="DINHEIRO"'):
            self.assertContains(pdv_resp, opcao)

        vendas_dia = [
            (Venda.FormaPagamento.PIX, "2", "25.00"),       # R$ 50,00 recebido hoje
            (Venda.FormaPagamento.DINHEIRO, "1", "25.00"),  # R$ 25,00 recebido hoje
            (Venda.FormaPagamento.DEBITO, "3", "25.00"),    # R$ 75,00 recebido hoje
            (Venda.FormaPagamento.CREDITO, "4", "25.00"),   # R$ 100,00 vendido hoje, a receber
        ]
        for forma, qtd, preco in vendas_dia:
            resp = self.client.post(
                reverse("vendas:nova"),
                {
                    "cliente": "",
                    "forma_pagamento": forma,
                    "desconto": "0.00",
                    "observacao": "",
                    "acao": "finalizar",
                    "produto_id": [str(produto.pk)],
                    "quantidade": [qtd],
                    "preco_unitario": [preco],
                },
            )
            self.assertEqual(resp.status_code, 302)

        rel = gerar_relatorio_recebimentos(hoje, hoje)
        self.assertEqual(rel["qtd_vendas"], 4)
        self.assertEqual(rel["total_vendido"], Decimal("250.00"))
        self.assertEqual(rel["total_recebido"], Decimal("150.00"))
        self.assertEqual(rel["total_a_receber_periodo"], Decimal("100.00"))

        por_forma = {row["codigo"]: row for row in rel["por_forma"]}
        self.assertEqual(por_forma["PIX"]["total_recebido"], Decimal("50.00"))
        self.assertEqual(por_forma["DINHEIRO"]["total_recebido"], Decimal("25.00"))
        self.assertEqual(por_forma["DEBITO"]["total_recebido"], Decimal("75.00"))
        self.assertEqual(por_forma["CREDITO"]["total_vendido"], Decimal("100.00"))
        self.assertEqual(por_forma["CREDITO"]["total_a_receber"], Decimal("100.00"))
        self.assertEqual(por_forma["CREDITO"]["total_recebido"], Decimal("0.00"))

        rel_resp = self.client.get(reverse("financeiro:relatorio_diario"))
        self.assertEqual(rel_resp.status_code, 200)
        self.assertContains(rel_resp, "250,00")
        self.assertContains(rel_resp, "150,00")
        self.assertContains(rel_resp, "100,00")

    def test_conciliacao_bancaria_entradas_saidas_csv_e_dre(self):
        hoje = timezone.localdate()

        # 1. Cadastra conta bancária via tela /financeiro/bancos/ com saldo inicial R$ 1.000,00
        resp_banco = self.client.post(
            reverse("financeiro:bancos"),
            {
                "nome": "Conta Corrente Itaú",
                "banco": "Itaú",
                "agencia": "0123",
                "numero_conta": "45678-9",
                "tipo": ContaBancaria.TipoConta.CORRENTE,
                "saldo_inicial": "1000.00",
                "padrao": "on",
            },
        )
        self.assertEqual(resp_banco.status_code, 302)
        banco = ContaBancaria.objects.get(nome="Conta Corrente Itaú")
        self.assertEqual(banco.saldo_atual, Decimal("1000.00"))

        # 2. Cria uma Conta a Receber em aberto (Venda no Crédito R$ 200,00) e uma Conta a Pagar em aberto (Luz R$ 150,00)
        cliente = Cliente.objects.create(nome="Carlos")
        produto = Produto.objects.create(
            nome="Caixa Térmica",
            sku="CONC-01",
            preco_custo=Decimal("80.00"),
            preco_venda=Decimal("200.00"),
            estoque_atual=Decimal("5.000"),
        )
        venda = Venda.objects.create(
            cliente=cliente,
            forma_pagamento=Venda.FormaPagamento.CREDITO,
            usuario=self.usuario,
        )
        ItemVenda.objects.create(venda=venda, produto=produto, quantidade=Decimal("1.000"))
        finalizar_venda(venda, usuario=self.usuario)
        conta_receber = ContaReceber.objects.get(venda=venda)
        self.assertEqual(conta_receber.status, ContaReceber.StatusConta.ABERTA)

        conta_pagar = ContaPagar.objects.create(
            descricao="Conta de Luz (12/2026)",
            categoria=ContaPagar.CategoriaDespesa.ENERGIA,
            valor=Decimal("150.00"),
            status=ContaPagar.StatusConta.ABERTA,
            usuario=self.usuario,
        )

        # 3. Importa extrato CSV com 3 linhas: Entrada +200, Saída -150, Tarifa -25
        csv_extrato = (
            "data;descricao;valor;documento\n"
            f"{hoje.strftime('%d/%m/%Y')};Repasse Cartao Credito;200,00;NSU01\n"
            f"{hoje.strftime('%d/%m/%Y')};Pgto Energia Eletrica;-150,00;BOL02\n"
            f"{hoje.strftime('%d/%m/%Y')};Tarifa Bancaria Mensal;-25,00;TAR03\n"
        )
        resp_csv = self.client.post(
            reverse("financeiro:conciliacao"),
            {
                "conta_bancaria": str(banco.pk),
                "acao": "importar_csv",
                "conteudo_csv": csv_extrato,
            },
        )
        self.assertEqual(resp_csv.status_code, 302)

        banco.refresh_from_db()
        # Saldo: 1000 + 200 - 150 - 25 = 1025,00
        self.assertEqual(banco.saldo_atual, Decimal("1025.00"))
        self.assertEqual(MovimentoBancario.objects.filter(conta_bancaria=banco).count(), 3)

        mov_entrada = MovimentoBancario.objects.get(documento="NSU01")
        mov_saida = MovimentoBancario.objects.get(documento="BOL02")
        mov_tarifa = MovimentoBancario.objects.get(documento="TAR03")

        # 4. Concilia Entrada com Conta a Receber (dá baixa automática!)
        resp_c1 = self.client.post(
            reverse("financeiro:conciliar_movimento", args=[mov_entrada.pk]),
            {"modo": "titulo", "titulo_id": str(conta_receber.pk)},
        )
        self.assertEqual(resp_c1.status_code, 302)
        mov_entrada.refresh_from_db()
        conta_receber.refresh_from_db()
        self.assertTrue(mov_entrada.conciliado)
        self.assertEqual(mov_entrada.conta_receber, conta_receber)
        self.assertEqual(conta_receber.status, ContaReceber.StatusConta.RECEBIDA)
        self.assertEqual(conta_receber.conta_bancaria, banco)

        # 5. Concilia Saída com Conta a Pagar (dá baixa automática!)
        resp_c2 = self.client.post(
            reverse("financeiro:conciliar_movimento", args=[mov_saida.pk]),
            {"modo": "titulo", "titulo_id": str(conta_pagar.pk)},
        )
        self.assertEqual(resp_c2.status_code, 302)
        mov_saida.refresh_from_db()
        conta_pagar.refresh_from_db()
        self.assertTrue(mov_saida.conciliado)
        self.assertEqual(mov_saida.conta_pagar, conta_pagar)
        self.assertEqual(conta_pagar.status, ContaPagar.StatusConta.PAGA)
        self.assertEqual(conta_pagar.conta_bancaria, banco)

        # 6. Concilia Tarifa direto na DRE (Despesas de Financiamentos)
        conta_tarifa_dre = obter_conta(COD_DESPESAS_FINANCIAMENTOS)
        resp_c3 = self.client.post(
            reverse("financeiro:conciliar_movimento", args=[mov_tarifa.pk]),
            {"modo": "dre", "conta_contabil_id": str(conta_tarifa_dre.pk)},
        )
        self.assertEqual(resp_c3.status_code, 302)
        mov_tarifa.refresh_from_db()
        self.assertTrue(mov_tarifa.conciliado)

        dre = gerar_dre(hoje, hoje)
        self.assertEqual(dre["despesas_financiamento"], Decimal("25.00"))

        # 7. Desconciliar e excluir movimento não conciliado recompondo saldo
        mov_extra_resp = self.client.post(
            reverse("financeiro:conciliacao"),
            {
                "conta_bancaria": str(banco.pk),
                "acao": "novo_movimento",
                "tipo": MovimentoBancario.TipoMovimento.ENTRADA,
                "data_movimento": hoje.isoformat(),
                "valor": "50.00",
                "descricao": "Lançamento duplicado",
                "documento": "DUP01",
            },
        )
        self.assertEqual(mov_extra_resp.status_code, 302)
        banco.refresh_from_db()
        self.assertEqual(banco.saldo_atual, Decimal("1075.00"))

        mov_dup = MovimentoBancario.objects.get(documento="DUP01")
        del_resp = self.client.post(
            reverse("financeiro:excluir_movimento", args=[mov_dup.pk])
        )
        self.assertEqual(del_resp.status_code, 302)
        banco.refresh_from_db()
        self.assertEqual(banco.saldo_atual, Decimal("1025.00"))

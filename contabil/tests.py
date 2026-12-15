from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from cadastros.models import Cliente, Fornecedor
from compras.models import ItemNotaFiscalEntrada, NotaFiscalEntrada
from compras.services import cancelar_nota_fiscal, lancar_nota_fiscal
from financeiro.models import ContaPagar, ContaReceber
from financeiro.services import baixar_conta_pagar
from produtos.models import Produto
from vendas.models import ItemVenda, Venda
from vendas.services import cancelar_venda, finalizar_venda

from .models import LancamentoContabil, PartidaContabil
from .services import (
    COD_CAIXA_BANCOS,
    COD_CBS_RECOLHER,
    COD_DESPESAS_FINANCEIRAS,
    COD_DESPESAS_FINANCIAMENTOS,
    COD_DESPESAS_INVESTIMENTOS,
    COD_DESPESAS_OPERACIONAIS,
    COD_IMPOSTO_SOBRE_LUCRO,
    COD_OPERACOES_DESCONTINUADAS,
    COD_RECEITA_VENDAS,
    COD_RECEITAS_INVESTIMENTOS,
    gerar_dre,
    gerar_dre_anual,
    gerar_dre_mensal,
    obter_conta,
    registrar_lancamento,
)

User = get_user_model()


class ContabilDREIntegracaoTests(TestCase):
    def setUp(self):
        self.usuario = User.objects.create_superuser(
            username="contador",
            email="contador@example.com",
            password="senha-segura-123",
        )
        self.fornecedor = Fornecedor.objects.create(nome="Distribuidora Alfa")
        self.cliente = Cliente.objects.create(nome="João Cliente")
        self.client.force_login(self.usuario)

    def test_fluxo_completo_erp_preenche_dre_exata(self):
        hoje = timezone.localdate()

        # 1. Entrada de NF de compra (10 un x R$ 10,00 = R$ 100,00 a prazo) -> Estoque (Ativo), não entra na DRE
        nf_compra = NotaFiscalEntrada.objects.create(
            tipo_nota=NotaFiscalEntrada.TipoNota.COM_ESTOQUE,
            fornecedor=self.fornecedor,
            numero="5001",
            serie="1",
            data_emissao=hoje,
            condicao_pagamento=NotaFiscalEntrada.CondicaoPagamento.A_PRAZO,
            forma_pagamento=ContaPagar.FormaPagamento.BOLETO,
            quantidade_parcelas=1,
            usuario=self.usuario,
        )
        ItemNotaFiscalEntrada.objects.create(
            nota_fiscal=nf_compra,
            sku_produto="DRE-001",
            nome_produto="Produto DRE",
            quantidade=Decimal("10.000"),
            custo_unitario=Decimal("10.00"),
            preco_venda_sugerido=Decimal("25.00"),
        )
        lancar_nota_fiscal(nf_compra, usuario=self.usuario)

        dre_apos_compra = gerar_dre(hoje, hoje)
        self.assertEqual(dre_apos_compra["receita_bruta"], Decimal("0.00"))
        self.assertEqual(dre_apos_compra["cmv"], Decimal("0.00"))
        self.assertEqual(dre_apos_compra["resultado_liquido"], Decimal("0.00"))

        # 2. Venda de 6 un x R$ 25,00 = R$ 150,00 com desconto R$ 10,00 (líquido R$ 140,00 via PIX)
        produto = Produto.objects.get(sku="DRE-001")
        venda = Venda.objects.create(
            cliente=self.cliente,
            forma_pagamento=Venda.FormaPagamento.PIX,
            desconto=Decimal("10.00"),
            usuario=self.usuario,
        )
        ItemVenda.objects.create(
            venda=venda,
            produto=produto,
            quantidade=Decimal("6.000"),
            preco_unitario=Decimal("25.00"),
        )
        finalizar_venda(venda, usuario=self.usuario)

        conta_rec = ContaReceber.objects.get(venda=venda)
        self.assertEqual(conta_rec.status, ContaReceber.StatusConta.RECEBIDA)
        self.assertTrue(conta_rec.recebido_a_vista)
        self.assertEqual(conta_rec.valor, Decimal("140.00"))

        # 3. Nota avulsa de R$ 30,00 paga à vista -> Despesa Operacional na DRE
        nf_avulsa = NotaFiscalEntrada.objects.create(
            tipo_nota=NotaFiscalEntrada.TipoNota.AVULSA,
            numero="AV-500",
            serie="1",
            data_emissao=hoje,
            descricao_avulsa="Frete e embalagem",
            valor_avulso=Decimal("30.00"),
            condicao_pagamento=NotaFiscalEntrada.CondicaoPagamento.A_VISTA,
            forma_pagamento=ContaPagar.FormaPagamento.DINHEIRO,
            usuario=self.usuario,
        )
        lancar_nota_fiscal(nf_avulsa, usuario=self.usuario)

        # 4. Tarifa bancária manual de R$ 5,00 -> Despesa Financeira na DRE
        registrar_lancamento(
            data_competencia=hoje,
            historico="Tarifa bancária mensal",
            usuario=self.usuario,
            partidas=[
                (obter_conta(COD_DESPESAS_FINANCEIRAS), PartidaContabil.TipoPartida.DEBITO, Decimal("5.00")),
                (obter_conta(COD_CAIXA_BANCOS), PartidaContabil.TipoPartida.CREDITO, Decimal("5.00")),
            ],
        )

        # 5. Pagamento da conta a pagar da NF de compra (não deve duplicar custo na DRE)
        conta_pagar = nf_compra.contas_pagar.get()
        baixar_conta_pagar(conta_pagar, usuario=self.usuario)

        # 6. Conferência exata de todas as linhas da DRE
        dre = gerar_dre(hoje, hoje)
        self.assertEqual(dre["receita_bruta"], Decimal("150.00"))
        self.assertEqual(dre["deducoes"], Decimal("10.00"))
        self.assertEqual(dre["receita_liquida"], Decimal("140.00"))
        self.assertEqual(dre["cmv"], Decimal("60.00"))
        self.assertEqual(dre["lucro_bruto"], Decimal("80.00"))
        self.assertEqual(dre["despesas_operacionais"], Decimal("30.00"))
        self.assertEqual(dre["resultado_operacional"], Decimal("50.00"))
        self.assertEqual(dre["despesas_financeiras"], Decimal("5.00"))
        self.assertEqual(dre["resultado_liquido"], Decimal("45.00"))
        self.assertEqual(dre["margem_bruta_pct"], Decimal("57.14"))
        self.assertEqual(dre["margem_liquida_pct"], Decimal("32.14"))

        # 7. Tela web da DRE renderiza os resultados corretamente
        resp_dre = self.client.get(reverse("contabil:dre"))
        self.assertEqual(resp_dre.status_code, 200)
        self.assertContains(resp_dre, "150,00")
        self.assertContains(resp_dre, "45,00")

    def test_cancelamento_venda_e_nf_avulsa_estorna_dre(self):
        hoje = timezone.localdate()
        produto = Produto.objects.create(
            nome="Mouse Sem Fio",
            sku="INF-001",
            preco_custo=Decimal("40.00"),
            preco_venda=Decimal("90.00"),
            estoque_atual=Decimal("5.000"),
        )
        venda = Venda.objects.create(
            forma_pagamento=Venda.FormaPagamento.PIX,
            usuario=self.usuario,
        )
        ItemVenda.objects.create(venda=venda, produto=produto, quantidade=Decimal("2.000"))
        finalizar_venda(venda, usuario=self.usuario)

        nf_avulsa = NotaFiscalEntrada.objects.create(
            tipo_nota=NotaFiscalEntrada.TipoNota.AVULSA,
            numero="AV-999",
            serie="1",
            data_emissao=hoje,
            descricao_avulsa="Serviço avulso",
            valor_avulso=Decimal("20.00"),
            condicao_pagamento=NotaFiscalEntrada.CondicaoPagamento.A_VISTA,
            forma_pagamento=ContaPagar.FormaPagamento.PIX,
            usuario=self.usuario,
        )
        lancar_nota_fiscal(nf_avulsa, usuario=self.usuario)

        cancelar_venda(venda, usuario=self.usuario)
        cancelar_nota_fiscal(nf_avulsa, usuario=self.usuario)

        dre = gerar_dre(hoje, hoje)
        self.assertEqual(dre["receita_bruta"], Decimal("0.00"))
        self.assertEqual(dre["cmv"], Decimal("0.00"))
        self.assertEqual(dre["despesas_operacionais"], Decimal("0.00"))
        self.assertEqual(dre["resultado_liquido"], Decimal("0.00"))

    def test_venda_a_prazo_gera_conta_receber_e_baixa_sem_duplicar_receita(self):
        hoje = timezone.localdate()
        produto = Produto.objects.create(
            nome="Teclado Mecânico",
            sku="INF-002",
            preco_custo=Decimal("100.00"),
            preco_venda=Decimal("200.00"),
            estoque_atual=Decimal("3.000"),
        )
        venda = Venda.objects.create(
            cliente=self.cliente,
            forma_pagamento=Venda.FormaPagamento.BOLETO,
            usuario=self.usuario,
        )
        ItemVenda.objects.create(venda=venda, produto=produto, quantidade=Decimal("1.000"))
        finalizar_venda(venda, usuario=self.usuario)

        conta_rec = ContaReceber.objects.get(venda=venda)
        self.assertEqual(conta_rec.status, ContaReceber.StatusConta.ABERTA)
        self.assertFalse(conta_rec.recebido_a_vista)

        resp = self.client.post(
            reverse("financeiro:baixar_conta_receber", args=[conta_rec.pk])
        )
        self.assertEqual(resp.status_code, 302)
        conta_rec.refresh_from_db()
        self.assertEqual(conta_rec.status, ContaReceber.StatusConta.RECEBIDA)

        dre = gerar_dre(hoje, hoje)
        self.assertEqual(dre["receita_bruta"], Decimal("200.00"))
        self.assertEqual(dre["cmv"], Decimal("100.00"))
        self.assertEqual(dre["resultado_liquido"], Decimal("100.00"))

    def test_lancamento_desbalanceado_bloqueado_e_manual_via_web(self):
        conta_d = obter_conta(COD_DESPESAS_FINANCEIRAS)
        conta_c = obter_conta(COD_CAIXA_BANCOS)

        with self.assertRaises(ValidationError):
            registrar_lancamento(
                historico="Desbalanceado",
                partidas=[
                    (conta_d, PartidaContabil.TipoPartida.DEBITO, Decimal("50.00")),
                    (conta_c, PartidaContabil.TipoPartida.CREDITO, Decimal("40.00")),
                ],
            )

        resp = self.client.post(
            reverse("contabil:novo_lancamento"),
            {
                "data_competencia": timezone.localdate().isoformat(),
                "valor": "15.00",
                "documento_referencia": "TAR-01",
                "historico": "Tarifa TED",
                "conta_debito": str(conta_d.pk),
                "conta_credito": str(conta_c.pk),
            },
        )
        self.assertEqual(resp.status_code, 302)
        lanc = LancamentoContabil.objects.get(documento_referencia="TAR-01")
        self.assertEqual(lanc.total_debitos, Decimal("15.00"))

        resp_estorno = self.client.post(
            reverse("contabil:estornar_lancamento", args=[lanc.pk])
        )
        self.assertEqual(resp_estorno.status_code, 302)
        lanc.refresh_from_db()
        self.assertTrue(lanc.foi_estornado)

    def test_dre_mensal_e_dre_anual_consolidada_jan_dez(self):
        caixa = obter_conta(COD_CAIXA_BANCOS)
        receita = obter_conta(COD_RECEITA_VENDAS)
        despesa = obter_conta(COD_DESPESAS_OPERACIONAIS)

        # Janeiro/2026: Receita 500, Despesa 100 -> Lucro 400
        registrar_lancamento(
            data_competencia=date(2026, 1, 15),
            historico="Vendas Janeiro",
            partidas=[
                (caixa, PartidaContabil.TipoPartida.DEBITO, Decimal("500.00")),
                (receita, PartidaContabil.TipoPartida.CREDITO, Decimal("500.00")),
            ],
        )
        registrar_lancamento(
            data_competencia=date(2026, 1, 20),
            historico="Aluguel Janeiro",
            partidas=[
                (despesa, PartidaContabil.TipoPartida.DEBITO, Decimal("100.00")),
                (caixa, PartidaContabil.TipoPartida.CREDITO, Decimal("100.00")),
            ],
        )

        # Março/2026: Receita 800, Despesa 250 -> Lucro 550
        registrar_lancamento(
            data_competencia=date(2026, 3, 10),
            historico="Vendas Março",
            partidas=[
                (caixa, PartidaContabil.TipoPartida.DEBITO, Decimal("800.00")),
                (receita, PartidaContabil.TipoPartida.CREDITO, Decimal("800.00")),
            ],
        )
        registrar_lancamento(
            data_competencia=date(2026, 3, 18),
            historico="Energia Março",
            partidas=[
                (despesa, PartidaContabil.TipoPartida.DEBITO, Decimal("250.00")),
                (caixa, PartidaContabil.TipoPartida.CREDITO, Decimal("250.00")),
            ],
        )

        dre_jan = gerar_dre_mensal(2026, 1)
        self.assertEqual(dre_jan["receita_bruta"], Decimal("500.00"))
        self.assertEqual(dre_jan["despesas_operacionais"], Decimal("100.00"))
        self.assertEqual(dre_jan["resultado_liquido"], Decimal("400.00"))

        dre_anual = gerar_dre_anual(2026)
        self.assertEqual(dre_anual["consolidado"]["receita_bruta"], Decimal("1300.00"))
        self.assertEqual(dre_anual["consolidado"]["despesas_operacionais"], Decimal("350.00"))
        self.assertEqual(dre_anual["consolidado"]["resultado_liquido"], Decimal("950.00"))
        self.assertEqual(len(dre_anual["meses"]), 12)
        self.assertEqual(dre_anual["meses"][0]["resultado_liquido"], Decimal("400.00"))
        self.assertEqual(dre_anual["meses"][1]["resultado_liquido"], Decimal("0.00"))
        self.assertEqual(dre_anual["meses"][2]["resultado_liquido"], Decimal("550.00"))

        resp_mensal = self.client.get(f"{reverse('contabil:dre')}?modo=mensal&ano=2026&mes=1")
        self.assertEqual(resp_mensal.status_code, 200)
        self.assertContains(resp_mensal, "Janeiro de 2026")
        self.assertContains(resp_mensal, "400,00")

        resp_anual = self.client.get(f"{reverse('contabil:dre')}?modo=anual&ano=2026")
        self.assertEqual(resp_anual.status_code, 200)
        self.assertContains(resp_anual, "Exercício Anual de 2026")
        self.assertContains(resp_anual, "Evolução Mensal da DRE")
        self.assertContains(resp_anual, "950,00")

    def test_dre_2027_cpc51_categorias_subtotais_comparativo_e_cbs_por_fora(self):
        caixa = obter_conta(COD_CAIXA_BANCOS)
        receita = obter_conta(COD_RECEITA_VENDAS)
        cbs_recolher = obter_conta(COD_CBS_RECOLHER)
        rec_inv = obter_conta(COD_RECEITAS_INVESTIMENTOS)
        desp_inv = obter_conta(COD_DESPESAS_INVESTIMENTOS)
        desp_fin = obter_conta(COD_DESPESAS_FINANCIAMENTOS)
        irpj_csll = obter_conta(COD_IMPOSTO_SOBRE_LUCRO)
        op_desc = obter_conta(COD_OPERACOES_DESCONTINUADAS)

        # Exercício anterior (2026) para comparativo retroativo obrigatório pelo CPC 51
        registrar_lancamento(
            data_competencia=date(2026, 6, 15),
            historico="Receita 2026",
            partidas=[
                (caixa, PartidaContabil.TipoPartida.DEBITO, Decimal("400.00")),
                (receita, PartidaContabil.TipoPartida.CREDITO, Decimal("400.00")),
            ],
        )

        # Exercício 2027:
        # 1. Venda de R$ 1.000,00 + CBS por fora R$ 105,00 (patrimonial, não infla Receita Bruta)
        registrar_lancamento(
            data_competencia=date(2027, 2, 10),
            historico="Venda 2027 com CBS por fora",
            partidas=[
                (caixa, PartidaContabil.TipoPartida.DEBITO, Decimal("1105.00")),
                (receita, PartidaContabil.TipoPartida.CREDITO, Decimal("1000.00")),
                (cbs_recolher, PartidaContabil.TipoPartida.CREDITO, Decimal("105.00")),
            ],
        )
        # 2. Categoria de Investimentos: +120,00 rendimento, -20,00 taxa -> +100,00
        registrar_lancamento(
            data_competencia=date(2027, 2, 15),
            historico="Rendimento aplicação financeira",
            partidas=[
                (caixa, PartidaContabil.TipoPartida.DEBITO, Decimal("120.00")),
                (rec_inv, PartidaContabil.TipoPartida.CREDITO, Decimal("120.00")),
            ],
        )
        registrar_lancamento(
            data_competencia=date(2027, 2, 16),
            historico="Taxa administração aplicação",
            partidas=[
                (desp_inv, PartidaContabil.TipoPartida.DEBITO, Decimal("20.00")),
                (caixa, PartidaContabil.TipoPartida.CREDITO, Decimal("20.00")),
            ],
        )
        # 3. Categoria de Financiamentos: -60,00 juros empréstimo
        registrar_lancamento(
            data_competencia=date(2027, 2, 20),
            historico="Juros empréstimo capital de giro",
            partidas=[
                (desp_fin, PartidaContabil.TipoPartida.DEBITO, Decimal("60.00")),
                (caixa, PartidaContabil.TipoPartida.CREDITO, Decimal("60.00")),
            ],
        )
        # 4. Tributos sobre o Lucro: -150,00 IRPJ/CSLL
        registrar_lancamento(
            data_competencia=date(2027, 2, 25),
            historico="Provisão IRPJ/CSLL",
            partidas=[
                (irpj_csll, PartidaContabil.TipoPartida.DEBITO, Decimal("150.00")),
                (caixa, PartidaContabil.TipoPartida.CREDITO, Decimal("150.00")),
            ],
        )
        # 5. Operações Descontinuadas: -40,00
        registrar_lancamento(
            data_competencia=date(2027, 2, 26),
            historico="Encerramento filial",
            partidas=[
                (op_desc, PartidaContabil.TipoPartida.DEBITO, Decimal("40.00")),
                (caixa, PartidaContabil.TipoPartida.CREDITO, Decimal("40.00")),
            ],
        )

        dre_2027 = gerar_dre_anual(2027)
        c = dre_2027["consolidado"]

        # CBS por fora NÃO entra na Receita Bruta
        self.assertEqual(c["receita_bruta"], Decimal("1000.00"))
        # 1º subtotal obrigatório CPC 51: Lucro Operacional
        self.assertEqual(c["resultado_operacional"], Decimal("1000.00"))
        # Categoria de Investimentos e 2º subtotal obrigatório CPC 51
        self.assertEqual(c["resultado_investimentos"], Decimal("100.00"))
        self.assertEqual(c["resultado_antes_financiamento_tributos"], Decimal("1100.00"))
        # Categoria de Financiamentos -> LAIR
        self.assertEqual(c["resultado_financiamento"], Decimal("-60.00"))
        self.assertEqual(c["resultado_antes_tributos"], Decimal("1040.00"))
        # Tributos sobre o lucro -> Operações continuadas
        self.assertEqual(c["resultado_operacoes_continuadas"], Decimal("890.00"))
        # Operações descontinuadas -> Resultado Líquido
        self.assertEqual(c["operacoes_descontinuadas"], Decimal("40.00"))
        self.assertEqual(c["resultado_liquido"], Decimal("850.00"))
        # Comparativo retroativo 2026
        self.assertEqual(c["comparativo"]["resultado_liquido"], Decimal("400.00"))

        resp = self.client.get(f"{reverse('contabil:dre')}?modo=anual&ano=2027")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "CPC 51 / IFRS 18")
        self.assertContains(resp, "Comparativo 2026")
        self.assertContains(resp, "1100,00")
        self.assertContains(resp, "850,00")
        self.assertContains(resp, "400,00")

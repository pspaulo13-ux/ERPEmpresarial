import calendar
from collections import defaultdict
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.db.models.functions import ExtractMonth
from django.utils import timezone

from .models import ContaContabil, LancamentoContabil, PartidaContabil

# Códigos padrão do Plano de Contas do ERP (CPC 51 / IFRS 18 + Reforma Tributária 2027)
COD_CAIXA_BANCOS = "1.1.01"
COD_CLIENTES_RECEBER = "1.1.02"
COD_ESTOQUE_MERCADORIAS = "1.1.03"
COD_CBS_RECUPERAR = "1.1.04"
COD_IBS_RECUPERAR = "1.1.05"

COD_FORNECEDORES_PAGAR = "2.1.01"
COD_CBS_RECOLHER = "2.1.02"
COD_IBS_RECOLHER = "2.1.03"

# 1. Categoria Operacional (CPC 51 / IFRS 18)
COD_RECEITA_VENDAS = "3.1.01"
COD_OUTRAS_RECEITAS = "3.1.09"
COD_DESCONTOS_CONCEDIDOS = "3.2.01"
COD_IMPOSTOS_TAXAS = "3.2.02"
COD_IMPOSTO_SELETIVO = "3.2.03"
COD_CMV = "4.1.01"
COD_DESPESAS_OPERACIONAIS = "4.2.01"
COD_NOTAS_AVULSAS_SERVICOS = "4.2.02"
COD_AGUA_SANEAMENTO = "4.2.03"
COD_ENERGIA_ELETRICA = "4.2.04"
COD_INTERNET_TELEFONE = "4.2.05"
COD_ALUGUEL_CONDOMINIO = "4.2.06"
COD_OUTRAS_DESPESAS = "4.2.09"
COD_SALARIOS_ADM = "4.2.10"
COD_SALARIOS_OPERACIONAL = "4.2.11"
COD_DECIMO_TERCEIRO_FERIAS = "4.2.12"
COD_ENCARGOS_FGTS_INSS = "4.2.13"
COD_BENEFICIOS_PESSOAL = "4.2.14"

# 2. Categoria de Investimentos (CPC 51 / IFRS 18)
COD_RECEITAS_INVESTIMENTOS = "3.3.01"
COD_RECEITAS_FINANCEIRAS = COD_RECEITAS_INVESTIMENTOS  # alias de compatibilidade
COD_DESPESAS_INVESTIMENTOS = "4.3.02"

# 3. Categoria de Financiamentos (CPC 51 / IFRS 18)
COD_RECEITAS_FINANCIAMENTOS = "3.4.01"
COD_DESPESAS_FINANCIAMENTOS = "4.3.01"
COD_DESPESAS_FINANCEIRAS = COD_DESPESAS_FINANCIAMENTOS  # alias de compatibilidade

# 4. Tributos sobre o Lucro
COD_IMPOSTO_SOBRE_LUCRO = "4.4.01"

# 5. Operações Descontinuadas
COD_OPERACOES_DESCONTINUADAS = "4.5.01"

PLANO_CONTAS_PADRAO = [
    # Patrimonial (Ativo) — incluindo créditos IVA Dual 2027 ("por fora")
    (
        COD_CAIXA_BANCOS,
        "Caixa e Bancos",
        ContaContabil.TipoConta.ATIVO,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.NAO_APLICA,
    ),
    (
        COD_CLIENTES_RECEBER,
        "Clientes a Receber",
        ContaContabil.TipoConta.ATIVO,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.NAO_APLICA,
    ),
    (
        COD_ESTOQUE_MERCADORIAS,
        "Estoque de Mercadorias",
        ContaContabil.TipoConta.ATIVO,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.NAO_APLICA,
    ),
    (
        COD_CBS_RECUPERAR,
        "CBS a Recuperar (Crédito — Reforma 2027)",
        ContaContabil.TipoConta.ATIVO,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.NAO_APLICA,
    ),
    (
        COD_IBS_RECUPERAR,
        "IBS a Recuperar (Crédito — Reforma 2027)",
        ContaContabil.TipoConta.ATIVO,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.NAO_APLICA,
    ),
    # Patrimonial (Passivo) — incluindo tributos IVA Dual 2027 ("por fora")
    (
        COD_FORNECEDORES_PAGAR,
        "Fornecedores / Contas a Pagar",
        ContaContabil.TipoConta.PASSIVO,
        ContaContabil.Natureza.CREDORA,
        ContaContabil.GrupoDRE.NAO_APLICA,
    ),
    (
        COD_CBS_RECOLHER,
        "CBS a Recolher (Por fora — Reforma 2027)",
        ContaContabil.TipoConta.PASSIVO,
        ContaContabil.Natureza.CREDORA,
        ContaContabil.GrupoDRE.NAO_APLICA,
    ),
    (
        COD_IBS_RECOLHER,
        "IBS a Recolher (Por fora — Reforma 2027)",
        ContaContabil.TipoConta.PASSIVO,
        ContaContabil.Natureza.CREDORA,
        ContaContabil.GrupoDRE.NAO_APLICA,
    ),
    # 1. Categoria Operacional
    (
        COD_RECEITA_VENDAS,
        "Receita Bruta de Vendas (líquida de CBS/IBS por fora)",
        ContaContabil.TipoConta.RECEITA,
        ContaContabil.Natureza.CREDORA,
        ContaContabil.GrupoDRE.RECEITA_BRUTA,
    ),
    (
        COD_OUTRAS_RECEITAS,
        "Outras Receitas Operacionais",
        ContaContabil.TipoConta.RECEITA,
        ContaContabil.Natureza.CREDORA,
        ContaContabil.GrupoDRE.RECEITA_BRUTA,
    ),
    (
        COD_DESCONTOS_CONCEDIDOS,
        "Descontos Incondicionais e Abatimentos",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DEDUCAO_RECEITA,
    ),
    (
        COD_IMPOSTOS_TAXAS,
        "Tributos sobre Vendas (Transição ICMS / ISS)",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DEDUCAO_RECEITA,
    ),
    (
        COD_IMPOSTO_SELETIVO,
        "Imposto Seletivo (IS — Reforma 2027)",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DEDUCAO_RECEITA,
    ),
    (
        COD_CMV,
        "Custo das Mercadorias Vendidas (CMV)",
        ContaContabil.TipoConta.CUSTO,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.CMV,
    ),
    (
        COD_DESPESAS_OPERACIONAIS,
        "Despesas Operacionais e Administrativas",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DESPESA_OPERACIONAL,
    ),
    (
        COD_NOTAS_AVULSAS_SERVICOS,
        "Notas Avulsas e Serviços de Terceiros",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DESPESA_OPERACIONAL,
    ),
    (
        COD_AGUA_SANEAMENTO,
        "Água e Saneamento",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DESPESA_OPERACIONAL,
    ),
    (
        COD_ENERGIA_ELETRICA,
        "Energia Elétrica (Luz)",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DESPESA_OPERACIONAL,
    ),
    (
        COD_INTERNET_TELEFONE,
        "Internet e Telefone",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DESPESA_OPERACIONAL,
    ),
    (
        COD_ALUGUEL_CONDOMINIO,
        "Aluguel e Condomínio",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DESPESA_OPERACIONAL,
    ),
    (
        COD_OUTRAS_DESPESAS,
        "Outras Despesas Operacionais",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DESPESA_OPERACIONAL,
    ),
    (
        COD_SALARIOS_ADM,
        "Salários e Ordenados — Administrativo",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DESPESA_OPERACIONAL,
    ),
    (
        COD_SALARIOS_OPERACIONAL,
        "Salários e Ordenados — Operacional / Comercial",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DESPESA_OPERACIONAL,
    ),
    (
        COD_DECIMO_TERCEIRO_FERIAS,
        "13º Salário e Férias",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DESPESA_OPERACIONAL,
    ),
    (
        COD_ENCARGOS_FGTS_INSS,
        "Encargos Sociais — FGTS e INSS",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DESPESA_OPERACIONAL,
    ),
    (
        COD_BENEFICIOS_PESSOAL,
        "Benefícios e Outros Custos de Pessoal (VT/VA/Rescisão)",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DESPESA_OPERACIONAL,
    ),
    # 2. Categoria de Investimentos (CPC 51 / IFRS 18)
    (
        COD_RECEITAS_INVESTIMENTOS,
        "Rendimentos de Aplicações e Investimentos",
        ContaContabil.TipoConta.RECEITA,
        ContaContabil.Natureza.CREDORA,
        ContaContabil.GrupoDRE.RECEITA_INVESTIMENTO,
    ),
    (
        COD_DESPESAS_INVESTIMENTOS,
        "Despesas e Perdas com Investimentos",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DESPESA_INVESTIMENTO,
    ),
    # 3. Categoria de Financiamentos (CPC 51 / IFRS 18)
    (
        COD_RECEITAS_FINANCIAMENTOS,
        "Receitas de Financiamentos / Variação Monetária Ativa",
        ContaContabil.TipoConta.RECEITA,
        ContaContabil.Natureza.CREDORA,
        ContaContabil.GrupoDRE.RECEITA_FINANCIAMENTO,
    ),
    (
        COD_DESPESAS_FINANCIAMENTOS,
        "Juros e Encargos de Financiamentos / Tarifas",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.DESPESA_FINANCIAMENTO,
    ),
    # 4. Tributos sobre o Lucro
    (
        COD_IMPOSTO_SOBRE_LUCRO,
        "IRPJ / CSLL (Tributos sobre o Lucro)",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.IMPOSTO_SOBRE_LUCRO,
    ),
    # 5. Operações Descontinuadas
    (
        COD_OPERACOES_DESCONTINUADAS,
        "Resultado de Operações Descontinuadas",
        ContaContabil.TipoConta.DESPESA,
        ContaContabil.Natureza.DEVEDORA,
        ContaContabil.GrupoDRE.OPERACAO_DESCONTINUADA,
    ),
]


def garantir_plano_contas_padrao() -> dict[str, ContaContabil]:
    """Cria (se não existirem) todas as contas padrão 2027 (CPC 51 + Reforma Tributária)."""
    contas = {}
    for codigo, nome, tipo, natureza, grupo_dre in PLANO_CONTAS_PADRAO:
        conta, criado = ContaContabil.objects.get_or_create(
            codigo=codigo,
            defaults={
                "nome": nome,
                "tipo": tipo,
                "natureza": natureza,
                "grupo_dre": grupo_dre,
                "aceita_lancamento": True,
                "ativo": True,
            },
        )
        if not criado and conta.grupo_dre in ("RECEITA_FINANCEIRA", "DESPESA_FINANCEIRA"):
            conta.grupo_dre = grupo_dre
            conta.nome = nome
            conta.save(update_fields=["grupo_dre", "nome"])
        contas[codigo] = conta
    return contas


def obter_conta(codigo: str) -> ContaContabil:
    conta = ContaContabil.objects.filter(codigo=codigo).first()
    if conta is None:
        contas = garantir_plano_contas_padrao()
        conta = contas.get(codigo)
    if conta is None:
        raise ValidationError(f"Conta contábil '{codigo}' não encontrada.")
    return conta


def registrar_lancamento(
    *,
    historico: str,
    partidas: list[tuple[ContaContabil, str, Decimal]],
    data_competencia: date | None = None,
    documento_referencia: str = "",
    origem: str = LancamentoContabil.OrigemLancamento.MANUAL,
    usuario=None,
    venda=None,
    nota_fiscal_entrada=None,
    conta_pagar=None,
    conta_receber=None,
    lancamento_origem=None,
) -> LancamentoContabil:
    """
    Registra um lançamento contábil em partida dobrada de forma atômica,
    validando que o total de débitos seja exatamente igual ao total de créditos.
    """
    historico = (historico or "").strip()
    if not historico:
        raise ValidationError("Informe o histórico do lançamento contábil.")

    if len(partidas) < 2:
        raise ValidationError(
            "Um lançamento contábil precisa de ao menos duas partidas (débito e crédito)."
        )

    total_debitos = Decimal("0.00")
    total_creditos = Decimal("0.00")
    partidas_validadas = []

    for conta, tipo, valor in partidas:
        if not conta.aceita_lancamento:
            raise ValidationError(
                f"A conta {conta.codigo} ({conta.nome}) não aceita lançamentos."
            )
        valor_q = Decimal(valor).quantize(Decimal("0.01"))
        if valor_q <= 0:
            raise ValidationError("O valor de cada partida deve ser maior que zero.")
        if tipo == PartidaContabil.TipoPartida.DEBITO:
            total_debitos += valor_q
        elif tipo == PartidaContabil.TipoPartida.CREDITO:
            total_creditos += valor_q
        else:
            raise ValidationError(f"Tipo de partida inválido: {tipo}.")
        partidas_validadas.append((conta, tipo, valor_q))

    if total_debitos != total_creditos:
        raise ValidationError(
            f"Lançamento desbalanceado: Débitos (R$ {total_debitos:.2f}) != "
            f"Créditos (R$ {total_creditos:.2f})."
        )

    with transaction.atomic():
        lancamento = LancamentoContabil.objects.create(
            data_competencia=data_competencia or timezone.localdate(),
            historico=historico,
            documento_referencia=documento_referencia.strip(),
            origem=origem,
            lancamento_origem=lancamento_origem,
            venda=venda,
            nota_fiscal_entrada=nota_fiscal_entrada,
            conta_pagar=conta_pagar,
            conta_receber=conta_receber,
            usuario=usuario,
        )
        PartidaContabil.objects.bulk_create(
            [
                PartidaContabil(
                    lancamento=lancamento,
                    conta=conta,
                    tipo=tipo,
                    valor=valor_q,
                )
                for conta, tipo, valor_q in partidas_validadas
            ]
        )
        return lancamento


def estornar_lancamento(
    lancamento: LancamentoContabil,
    *,
    usuario=None,
    historico: str = "",
    data_competencia: date | None = None,
) -> LancamentoContabil:
    """Cria o lançamento inverso (troca D <-> C) para estornar um lançamento anterior."""
    with transaction.atomic():
        origem = (
            LancamentoContabil.objects.select_for_update()
            .prefetch_related("partidas__conta")
            .get(pk=lancamento.pk)
        )
        if origem.lancamento_origem_id is not None:
            raise ValidationError("Não é possível estornar um lançamento de estorno.")
        if LancamentoContabil.objects.filter(lancamento_origem_id=origem.pk).exists():
            raise ValidationError(f"Lançamento #{origem.pk} já foi estornado.")

        partidas_inversas = []
        for partida in origem.partidas.all():
            tipo_inverso = (
                PartidaContabil.TipoPartida.CREDITO
                if partida.tipo == PartidaContabil.TipoPartida.DEBITO
                else PartidaContabil.TipoPartida.DEBITO
            )
            partidas_inversas.append((partida.conta, tipo_inverso, partida.valor))

        texto_hist = historico.strip() or f"Estorno do lançamento #{origem.pk}: {origem.historico}"
        return registrar_lancamento(
            data_competencia=data_competencia or origem.data_competencia,
            historico=texto_hist[:255],
            partidas=partidas_inversas,
            documento_referencia=origem.documento_referencia,
            origem=LancamentoContabil.OrigemLancamento.ESTORNO,
            lancamento_origem=origem,
            venda=origem.venda,
            nota_fiscal_entrada=origem.nota_fiscal_entrada,
            conta_pagar=origem.conta_pagar,
            conta_receber=origem.conta_receber,
            usuario=usuario or origem.usuario,
        )


def _conta_despesa_por_categoria(categoria: str) -> ContaContabil:
    mapa = {
        "COMPRA": COD_ESTOQUE_MERCADORIAS,
        "NOTA_AVULSA": COD_NOTAS_AVULSAS_SERVICOS,
        "AGUA": COD_AGUA_SANEAMENTO,
        "ENERGIA": COD_ENERGIA_ELETRICA,
        "INTERNET_TELEFONE": COD_INTERNET_TELEFONE,
        "ALUGUEL": COD_ALUGUEL_CONDOMINIO,
        "RH": COD_SALARIOS_OPERACIONAL,
        "OPERACIONAL": COD_DESPESAS_OPERACIONAIS,
        "IMPOSTOS": COD_IMPOSTOS_TAXAS,
        "OUTROS": COD_OUTRAS_DESPESAS,
    }
    return obter_conta(mapa.get(categoria, COD_OUTRAS_DESPESAS))


def contabilizar_nota_fiscal(nota_fiscal, *, usuario=None) -> LancamentoContabil | None:
    """
    Contabiliza uma NF de entrada:
    - NF de Compra (COM_ESTOQUE): D Estoque de Mercadorias / C Caixa (à vista) ou Fornecedores (a prazo)
    - Nota Avulsa (AVULSA): D Notas Avulsas e Serviços (DRE) / C Caixa (à vista) ou Fornecedores (a prazo)
    """
    valor = nota_fiscal.valor_total
    if valor <= 0:
        return None

    conta_debito = (
        obter_conta(COD_ESTOQUE_MERCADORIAS)
        if nota_fiscal.tipo_nota == nota_fiscal.TipoNota.COM_ESTOQUE
        else obter_conta(COD_NOTAS_AVULSAS_SERVICOS)
    )
    a_vista = nota_fiscal.condicao_pagamento == nota_fiscal.CondicaoPagamento.A_VISTA
    conta_credito = (
        obter_conta(COD_CAIXA_BANCOS)
        if a_vista
        else obter_conta(COD_FORNECEDORES_PAGAR)
    )
    origem_nome = (
        nota_fiscal.fornecedor.nome
        if nota_fiscal.fornecedor_id
        else (nota_fiscal.descricao_avulsa or "Nota avulsa")
    )
    condicao_txt = "à vista" if a_vista else "a prazo"
    return registrar_lancamento(
        data_competencia=nota_fiscal.data_emissao or timezone.localdate(),
        historico=f"{nota_fiscal.documento_referencia} - {origem_nome} ({condicao_txt})",
        documento_referencia=nota_fiscal.documento_referencia,
        origem=LancamentoContabil.OrigemLancamento.COMPRA_NF,
        nota_fiscal_entrada=nota_fiscal,
        usuario=usuario or nota_fiscal.usuario,
        partidas=[
            (conta_debito, PartidaContabil.TipoPartida.DEBITO, valor),
            (conta_credito, PartidaContabil.TipoPartida.CREDITO, valor),
        ],
    )


def contabilizar_conta_pagar_avulsa(conta_pagar, *, usuario=None) -> LancamentoContabil:
    """
    Contabiliza um lançamento avulso/recorrente criado no Contas a Pagar (sem NF).
    Reconhece a despesa por competência (impactando a DRE) contra Caixa (à vista) ou Fornecedores (a prazo).
    """
    conta_debito = conta_pagar.conta_contabil or _conta_despesa_por_categoria(
        conta_pagar.categoria
    )
    conta_credito = (
        obter_conta(COD_CAIXA_BANCOS)
        if conta_pagar.pago_a_vista
        else obter_conta(COD_FORNECEDORES_PAGAR)
    )
    return registrar_lancamento(
        data_competencia=conta_pagar.data_emissao or timezone.localdate(),
        historico=f"Despesa: {conta_pagar.descricao}",
        documento_referencia=conta_pagar.documento_referencia,
        origem=LancamentoContabil.OrigemLancamento.CONTA_PAGAR,
        conta_pagar=conta_pagar,
        usuario=usuario or conta_pagar.usuario,
        partidas=[
            (conta_debito, PartidaContabil.TipoPartida.DEBITO, conta_pagar.valor),
            (conta_credito, PartidaContabil.TipoPartida.CREDITO, conta_pagar.valor),
        ],
    )


def contabilizar_pagamento_conta_pagar(conta_pagar, *, usuario=None) -> LancamentoContabil:
    """Contabiliza a baixa/pagamento de uma conta a pagar a prazo (D Fornecedores / C Caixa)."""
    return registrar_lancamento(
        data_competencia=conta_pagar.data_pagamento or timezone.localdate(),
        historico=f"Pagamento de conta: {conta_pagar.descricao}",
        documento_referencia=conta_pagar.documento_referencia,
        origem=LancamentoContabil.OrigemLancamento.CONTA_PAGAR,
        conta_pagar=conta_pagar,
        nota_fiscal_entrada=conta_pagar.nota_fiscal_entrada,
        usuario=usuario or conta_pagar.usuario,
        partidas=[
            (obter_conta(COD_FORNECEDORES_PAGAR), PartidaContabil.TipoPartida.DEBITO, conta_pagar.valor),
            (obter_conta(COD_CAIXA_BANCOS), PartidaContabil.TipoPartida.CREDITO, conta_pagar.valor),
        ],
    )


def contabilizar_venda(
    venda,
    *,
    conta_receber=None,
    usuario=None,
) -> list[LancamentoContabil]:
    """
    Contabiliza uma venda finalizada:
    1. Receita Bruta (3.1.01) e Descontos Concedidos (3.2.01) contra Caixa (à vista) ou Clientes (a prazo).
    2. Custo das Mercadorias Vendidas - CMV (4.1.01) contra Estoque de Mercadorias (1.1.03).
    """
    lancamentos = []
    data_comp = (
        timezone.localdate(venda.finalizada_em)
        if venda.finalizada_em
        else timezone.localdate()
    )
    responsavel = usuario or venda.usuario
    receita_bruta = venda.subtotal_itens
    desconto = venda.desconto.quantize(Decimal("0.01"))
    valor_liquido = venda.valor_total

    a_vista = bool(conta_receber and conta_receber.recebido_a_vista)
    conta_ativo = (
        obter_conta(COD_CAIXA_BANCOS)
        if a_vista
        else obter_conta(COD_CLIENTES_RECEBER)
    )

    if receita_bruta > 0:
        partidas_receita = []
        if valor_liquido > 0:
            partidas_receita.append(
                (conta_ativo, PartidaContabil.TipoPartida.DEBITO, valor_liquido)
            )
        if desconto > 0:
            partidas_receita.append(
                (obter_conta(COD_DESCONTOS_CONCEDIDOS), PartidaContabil.TipoPartida.DEBITO, desconto)
            )
        partidas_receita.append(
            (obter_conta(COD_RECEITA_VENDAS), PartidaContabil.TipoPartida.CREDITO, receita_bruta)
        )
        lancamentos.append(
            registrar_lancamento(
                data_competencia=data_comp,
                historico=f"Receita de venda {venda.documento_referencia}",
                documento_referencia=venda.documento_referencia,
                origem=LancamentoContabil.OrigemLancamento.VENDA,
                venda=venda,
                conta_receber=conta_receber,
                usuario=responsavel,
                partidas=partidas_receita,
            )
        )

    cmv_total = Decimal("0.00")
    for item in venda.itens.select_related("produto", "movimentacao_estoque").all():
        custo_unit = (
            item.movimentacao_estoque.custo_unitario
            if item.movimentacao_estoque_id
            and item.movimentacao_estoque.custo_unitario is not None
            else item.produto.preco_custo
        )
        cmv_total += (item.quantidade * custo_unit).quantize(Decimal("0.01"))

    if cmv_total > 0:
        lancamentos.append(
            registrar_lancamento(
                data_competencia=data_comp,
                historico=f"CMV da {venda.documento_referencia}",
                documento_referencia=venda.documento_referencia,
                origem=LancamentoContabil.OrigemLancamento.VENDA,
                venda=venda,
                usuario=responsavel,
                partidas=[
                    (obter_conta(COD_CMV), PartidaContabil.TipoPartida.DEBITO, cmv_total),
                    (obter_conta(COD_ESTOQUE_MERCADORIAS), PartidaContabil.TipoPartida.CREDITO, cmv_total),
                ],
            )
        )

    return lancamentos


def contabilizar_recebimento_conta_receber(conta_receber, *, usuario=None) -> LancamentoContabil:
    """Contabiliza o recebimento de uma conta a receber a prazo (D Caixa / C Clientes)."""
    return registrar_lancamento(
        data_competencia=conta_receber.data_recebimento or timezone.localdate(),
        historico=f"Recebimento de conta: {conta_receber.descricao}",
        documento_referencia=conta_receber.documento_referencia,
        origem=LancamentoContabil.OrigemLancamento.CONTA_RECEBER,
        conta_receber=conta_receber,
        venda=conta_receber.venda,
        usuario=usuario or conta_receber.usuario,
        partidas=[
            (obter_conta(COD_CAIXA_BANCOS), PartidaContabil.TipoPartida.DEBITO, conta_receber.valor),
            (obter_conta(COD_CLIENTES_RECEBER), PartidaContabil.TipoPartida.CREDITO, conta_receber.valor),
        ],
    )


def _estornar_lancamentos_ativos(queryset, *, usuario=None, motivo: str = "") -> list[LancamentoContabil]:
    estornos = []
    for lanc in queryset.filter(lancamento_origem__isnull=True).order_by("id"):
        if not lanc.foi_estornado:
            hist = f"{motivo} (estorno #{lanc.pk})" if motivo else ""
            estornos.append(estornar_lancamento(lanc, usuario=usuario, historico=hist))
    return estornos


def estornar_lancamentos_da_nf(nota_fiscal, *, usuario=None) -> list[LancamentoContabil]:
    return _estornar_lancamentos_ativos(
        LancamentoContabil.objects.filter(nota_fiscal_entrada=nota_fiscal),
        usuario=usuario,
        motivo=f"Cancelamento da {nota_fiscal.documento_referencia}",
    )


def estornar_lancamentos_da_venda(venda, *, usuario=None) -> list[LancamentoContabil]:
    return _estornar_lancamentos_ativos(
        LancamentoContabil.objects.filter(venda=venda),
        usuario=usuario,
        motivo=f"Cancelamento da {venda.documento_referencia}",
    )


def estornar_lancamentos_da_conta_pagar(conta_pagar, *, usuario=None) -> list[LancamentoContabil]:
    return _estornar_lancamentos_ativos(
        LancamentoContabil.objects.filter(conta_pagar=conta_pagar),
        usuario=usuario,
        motivo=f"Cancelamento da conta #{conta_pagar.pk}",
    )


def gerar_dre(data_inicio: date, data_fim: date) -> dict:
    """
    Apura a Demonstração do Resultado do Exercício (DRE) conforme o padrão 2027
    (CPC 51 / NBC TG 51 / IFRS 18 + Reforma Tributária EC 132/2023):
      1. Categoria Operacional -> Subtotal obrigatório: Lucro/Prejuízo Operacional
      2. Categoria de Investimentos -> Subtotal obrigatório: Resultado antes do Financiamento e Tributos
      3. Categoria de Financiamentos -> Resultado antes dos Tributos sobre o Lucro (LAIR)
      4. Tributos sobre o Lucro (IRPJ / CSLL) -> Resultado das Operações Continuadas
      5. Operações Descontinuadas -> Resultado Líquido do Exercício
    """
    garantir_plano_contas_padrao()

    agregados = (
        PartidaContabil.objects.filter(
            lancamento__data_competencia__range=(data_inicio, data_fim),
        )
        .exclude(conta__grupo_dre=ContaContabil.GrupoDRE.NAO_APLICA)
        .values(
            "conta_id",
            "conta__codigo",
            "conta__nome",
            "conta__natureza",
            "conta__grupo_dre",
            "tipo",
        )
        .annotate(total=Sum("valor"))
    )

    saldos_por_conta: dict[int, dict] = {}
    for row in agregados:
        cid = row["conta_id"]
        if cid not in saldos_por_conta:
            saldos_por_conta[cid] = {
                "codigo": row["conta__codigo"],
                "nome": row["conta__nome"],
                "natureza": row["conta__natureza"],
                "grupo_dre": row["conta__grupo_dre"],
                "debitos": Decimal("0.00"),
                "creditos": Decimal("0.00"),
            }
        if row["tipo"] == PartidaContabil.TipoPartida.DEBITO:
            saldos_por_conta[cid]["debitos"] += row["total"] or Decimal("0.00")
        else:
            saldos_por_conta[cid]["creditos"] += row["total"] or Decimal("0.00")

    grupos_detalhe: dict[str, list[dict]] = defaultdict(list)
    totais_grupo: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))

    for item in sorted(saldos_por_conta.values(), key=lambda x: x["codigo"]):
        if item["natureza"] == ContaContabil.Natureza.CREDORA:
            saldo = (item["creditos"] - item["debitos"]).quantize(Decimal("0.01"))
        else:
            saldo = (item["debitos"] - item["creditos"]).quantize(Decimal("0.01"))

        if saldo == Decimal("0.00"):
            continue

        grupo = item["grupo_dre"]
        grupos_detalhe[grupo].append(
            {
                "codigo": item["codigo"],
                "nome": item["nome"],
                "valor": saldo,
            }
        )
        totais_grupo[grupo] += saldo

    # 1. Categoria Operacional
    receita_bruta = totais_grupo[ContaContabil.GrupoDRE.RECEITA_BRUTA].quantize(Decimal("0.01"))
    deducoes = totais_grupo[ContaContabil.GrupoDRE.DEDUCAO_RECEITA].quantize(Decimal("0.01"))
    receita_liquida = (receita_bruta - deducoes).quantize(Decimal("0.01"))

    cmv = totais_grupo[ContaContabil.GrupoDRE.CMV].quantize(Decimal("0.01"))
    lucro_bruto = (receita_liquida - cmv).quantize(Decimal("0.01"))

    despesas_operacionais = totais_grupo[ContaContabil.GrupoDRE.DESPESA_OPERACIONAL].quantize(Decimal("0.01"))
    resultado_operacional = (lucro_bruto - despesas_operacionais).quantize(Decimal("0.01"))

    # 2. Categoria de Investimentos
    receitas_investimento = totais_grupo[ContaContabil.GrupoDRE.RECEITA_INVESTIMENTO].quantize(Decimal("0.01"))
    despesas_investimento = totais_grupo[ContaContabil.GrupoDRE.DESPESA_INVESTIMENTO].quantize(Decimal("0.01"))
    resultado_investimentos = (receitas_investimento - despesas_investimento).quantize(Decimal("0.01"))
    resultado_antes_financiamento_tributos = (
        resultado_operacional + resultado_investimentos
    ).quantize(Decimal("0.01"))

    # 3. Categoria de Financiamentos
    receitas_financiamento = totais_grupo[ContaContabil.GrupoDRE.RECEITA_FINANCIAMENTO].quantize(Decimal("0.01"))
    despesas_financiamento = totais_grupo[ContaContabil.GrupoDRE.DESPESA_FINANCIAMENTO].quantize(Decimal("0.01"))
    resultado_financiamento = (receitas_financiamento - despesas_financiamento).quantize(Decimal("0.01"))
    resultado_antes_tributos = (
        resultado_antes_financiamento_tributos + resultado_financiamento
    ).quantize(Decimal("0.01"))

    # 4. Tributos sobre o Lucro
    impostos_sobre_lucro = totais_grupo[ContaContabil.GrupoDRE.IMPOSTO_SOBRE_LUCRO].quantize(Decimal("0.01"))
    resultado_operacoes_continuadas = (
        resultado_antes_tributos - impostos_sobre_lucro
    ).quantize(Decimal("0.01"))

    # 5. Operações Descontinuadas
    operacoes_descontinuadas = totais_grupo[ContaContabil.GrupoDRE.OPERACAO_DESCONTINUADA].quantize(Decimal("0.01"))
    resultado_liquido = (
        resultado_operacoes_continuadas - operacoes_descontinuadas
    ).quantize(Decimal("0.01"))

    if receita_liquida > 0:
        margem_bruta_pct = ((lucro_bruto / receita_liquida) * Decimal("100")).quantize(Decimal("0.01"))
        margem_operacional_pct = ((resultado_operacional / receita_liquida) * Decimal("100")).quantize(Decimal("0.01"))
        margem_liquida_pct = ((resultado_liquido / receita_liquida) * Decimal("100")).quantize(Decimal("0.01"))
    else:
        margem_bruta_pct = Decimal("0.00")
        margem_operacional_pct = Decimal("0.00")
        margem_liquida_pct = Decimal("0.00")

    return {
        "norma": "CPC 51 / NBC TG 51 (IFRS 18) + Reforma Tributária 2027",
        "data_inicio": data_inicio,
        "data_fim": data_fim,
        # 1. Operacional
        "receita_bruta": receita_bruta,
        "receita_bruta_itens": grupos_detalhe[ContaContabil.GrupoDRE.RECEITA_BRUTA],
        "deducoes": deducoes,
        "deducoes_itens": grupos_detalhe[ContaContabil.GrupoDRE.DEDUCAO_RECEITA],
        "receita_liquida": receita_liquida,
        "cmv": cmv,
        "cmv_itens": grupos_detalhe[ContaContabil.GrupoDRE.CMV],
        "lucro_bruto": lucro_bruto,
        "margem_bruta_pct": margem_bruta_pct,
        "despesas_operacionais": despesas_operacionais,
        "despesas_operacionais_itens": grupos_detalhe[ContaContabil.GrupoDRE.DESPESA_OPERACIONAL],
        "resultado_operacional": resultado_operacional,
        "margem_operacional_pct": margem_operacional_pct,
        # 2. Investimentos
        "receitas_investimento": receitas_investimento,
        "receitas_investimento_itens": grupos_detalhe[ContaContabil.GrupoDRE.RECEITA_INVESTIMENTO],
        "despesas_investimento": despesas_investimento,
        "despesas_investimento_itens": grupos_detalhe[ContaContabil.GrupoDRE.DESPESA_INVESTIMENTO],
        "resultado_investimentos": resultado_investimentos,
        "resultado_antes_financiamento_tributos": resultado_antes_financiamento_tributos,
        # 3. Financiamentos
        "receitas_financiamento": receitas_financiamento,
        "receitas_financiamento_itens": grupos_detalhe[ContaContabil.GrupoDRE.RECEITA_FINANCIAMENTO],
        "despesas_financiamento": despesas_financiamento,
        "despesas_financiamento_itens": grupos_detalhe[ContaContabil.GrupoDRE.DESPESA_FINANCIAMENTO],
        "resultado_financiamento": resultado_financiamento,
        "resultado_antes_tributos": resultado_antes_tributos,
        # 4. Tributos sobre o Lucro
        "impostos_sobre_lucro": impostos_sobre_lucro,
        "impostos_sobre_lucro_itens": grupos_detalhe[ContaContabil.GrupoDRE.IMPOSTO_SOBRE_LUCRO],
        "resultado_operacoes_continuadas": resultado_operacoes_continuadas,
        # 5. Operações Descontinuadas
        "operacoes_descontinuadas": operacoes_descontinuadas,
        "operacoes_descontinuadas_itens": grupos_detalhe[ContaContabil.GrupoDRE.OPERACAO_DESCONTINUADA],
        # Resultado final
        "resultado_liquido": resultado_liquido,
        "margem_liquida_pct": margem_liquida_pct,
        # Aliases de compatibilidade
        "receitas_financeiras": receitas_investimento,
        "despesas_financeiras": despesas_financiamento,
        "resultado_financeiro": (resultado_investimentos + resultado_financiamento).quantize(Decimal("0.01")),
    }


MESES_PT = [
    (1, "Jan", "Janeiro"),
    (2, "Fev", "Fevereiro"),
    (3, "Mar", "Março"),
    (4, "Abr", "Abril"),
    (5, "Mai", "Maio"),
    (6, "Jun", "Junho"),
    (7, "Jul", "Julho"),
    (8, "Ago", "Agosto"),
    (9, "Set", "Setembro"),
    (10, "Out", "Outubro"),
    (11, "Nov", "Novembro"),
    (12, "Dez", "Dezembro"),
]


def gerar_dre_mensal(ano: int, mes: int) -> dict:
    """Apura a DRE mensal e o comparativo do mesmo mês no ano anterior (CPC 51)."""
    ultimo_dia = calendar.monthrange(ano, mes)[1]
    dre = gerar_dre(date(ano, mes, 1), date(ano, mes, ultimo_dia))

    ano_ant = ano - 1
    ultimo_dia_ant = calendar.monthrange(ano_ant, mes)[1]
    dre["comparativo"] = gerar_dre(date(ano_ant, mes, 1), date(ano_ant, mes, ultimo_dia_ant))
    dre["comparativo_label"] = f"{MESES_PT[mes - 1][1]}/{ano_ant}"
    dre["ano"] = ano
    dre["mes"] = mes
    dre["mes_nome"] = MESES_PT[mes - 1][2]
    return dre


def gerar_dre_anual(ano: int) -> dict:
    """
    Apura a DRE consolidada do ano (CPC 51 / IFRS 18), o comparativo retroativo
    do ano anterior e o quadro evolutivo mês a mês (Jan a Dez).
    """
    consolidado = gerar_dre(date(ano, 1, 1), date(ano, 12, 31))
    comparativo = gerar_dre(date(ano - 1, 1, 1), date(ano - 1, 12, 31))
    consolidado["comparativo"] = comparativo
    consolidado["comparativo_label"] = str(ano - 1)

    agregados_mes = (
        PartidaContabil.objects.filter(
            lancamento__data_competencia__year=ano,
        )
        .exclude(conta__grupo_dre=ContaContabil.GrupoDRE.NAO_APLICA)
        .annotate(mes=ExtractMonth("lancamento__data_competencia"))
        .values("mes", "conta__natureza", "conta__grupo_dre", "tipo")
        .annotate(total=Sum("valor"))
    )

    grupos_por_mes: dict[int, dict[str, Decimal]] = {
        m: defaultdict(lambda: Decimal("0.00")) for m in range(1, 13)
    }

    for row in agregados_mes:
        mes_num = int(row["mes"])
        grupo = row["conta__grupo_dre"]
        valor = row["total"] or Decimal("0.00")
        if row["conta__natureza"] == ContaContabil.Natureza.CREDORA:
            sinal = Decimal("1") if row["tipo"] == PartidaContabil.TipoPartida.CREDITO else Decimal("-1")
        else:
            sinal = Decimal("1") if row["tipo"] == PartidaContabil.TipoPartida.DEBITO else Decimal("-1")
        grupos_por_mes[mes_num][grupo] += valor * sinal

    meses_resumo = []
    for mes_num, sigla, nome_mes in MESES_PT:
        g = grupos_por_mes[mes_num]
        rec_bruta = g[ContaContabil.GrupoDRE.RECEITA_BRUTA].quantize(Decimal("0.01"))
        deducoes = g[ContaContabil.GrupoDRE.DEDUCAO_RECEITA].quantize(Decimal("0.01"))
        rec_liquida = (rec_bruta - deducoes).quantize(Decimal("0.01"))
        cmv = g[ContaContabil.GrupoDRE.CMV].quantize(Decimal("0.01"))
        lucro_bruto = (rec_liquida - cmv).quantize(Decimal("0.01"))
        desp_op = g[ContaContabil.GrupoDRE.DESPESA_OPERACIONAL].quantize(Decimal("0.01"))
        res_op = (lucro_bruto - desp_op).quantize(Decimal("0.01"))

        res_inv = (
            g[ContaContabil.GrupoDRE.RECEITA_INVESTIMENTO]
            - g[ContaContabil.GrupoDRE.DESPESA_INVESTIMENTO]
        ).quantize(Decimal("0.01"))
        res_antes_fin_trib = (res_op + res_inv).quantize(Decimal("0.01"))

        res_fin = (
            g[ContaContabil.GrupoDRE.RECEITA_FINANCIAMENTO]
            - g[ContaContabil.GrupoDRE.DESPESA_FINANCIAMENTO]
        ).quantize(Decimal("0.01"))
        imp_lucro = g[ContaContabil.GrupoDRE.IMPOSTO_SOBRE_LUCRO].quantize(Decimal("0.01"))
        op_desc = g[ContaContabil.GrupoDRE.OPERACAO_DESCONTINUADA].quantize(Decimal("0.01"))
        res_liq = (res_antes_fin_trib + res_fin - imp_lucro - op_desc).quantize(Decimal("0.01"))

        meses_resumo.append(
            {
                "mes": mes_num,
                "sigla": sigla,
                "nome": nome_mes,
                "receita_bruta": rec_bruta,
                "deducoes": deducoes,
                "receita_liquida": rec_liquida,
                "cmv": cmv,
                "lucro_bruto": lucro_bruto,
                "despesas_operacionais": desp_op,
                "resultado_operacional": res_op,
                "resultado_investimentos": res_inv,
                "resultado_antes_financiamento_tributos": res_antes_fin_trib,
                "resultado_financiamento": res_fin,
                "impostos_sobre_lucro": imp_lucro,
                "operacoes_descontinuadas": op_desc,
                "resultado_liquido": res_liq,
            }
        )

    return {
        "ano": ano,
        "consolidado": consolidado,
        "comparativo": comparativo,
        "meses": meses_resumo,
    }

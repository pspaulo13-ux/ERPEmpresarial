import calendar
import csv
import io
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_DOWN

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from contabil.models import LancamentoContabil, PartidaContabil
from contabil.services import (
    COD_CAIXA_BANCOS,
    contabilizar_conta_pagar_avulsa,
    contabilizar_pagamento_conta_pagar,
    contabilizar_recebimento_conta_receber,
    estornar_lancamentos_da_conta_pagar,
    obter_conta,
    registrar_lancamento,
)

from .models import ContaBancaria, ContaPagar, ContaReceber, MovimentoBancario

FORMAS_RECEBIMENTO_A_VISTA = {
    ContaPagar.FormaPagamento.DINHEIRO,
    ContaPagar.FormaPagamento.PIX,
    ContaPagar.FormaPagamento.DEBITO,
}


def _dividir_em_parcelas(valor_total: Decimal, quantidade_parcelas: int) -> list[Decimal]:
    """Divide um valor total em N parcelas exatas em centavos."""
    if quantidade_parcelas <= 0:
        raise ValidationError("A quantidade de parcelas deve ser maior que zero.")
    valor_total = valor_total.quantize(Decimal("0.01"))
    if valor_total <= 0:
        raise ValidationError("O valor financeiro deve ser maior que zero.")

    valor_base = (valor_total / Decimal(quantidade_parcelas)).quantize(
        Decimal("0.01"),
        rounding=ROUND_DOWN,
    )
    diferenca = valor_total - (valor_base * quantidade_parcelas)
    parcelas = []
    for indice in range(quantidade_parcelas):
        valor_parcela = valor_base + (diferenca if indice == 0 else Decimal("0.00"))
        parcelas.append(valor_parcela)
    return parcelas


def gerar_contas_pagar_para_nf(nota_fiscal, *, usuario=None) -> list[ContaPagar]:
    """
    Gera os lançamentos de Contas a Pagar a partir de uma Nota Fiscal de Entrada.
    - À vista: gera 1 lançamento já quitado (status=PAGA, pago_a_vista=True).
    - A prazo: gera 1 ou N parcelas em aberto conforme quantidade_parcelas e vencimento.
    """
    valor_total = nota_fiscal.valor_total
    if valor_total <= 0:
        return []

    if nota_fiscal.contas_pagar.exclude(status=ContaPagar.StatusConta.CANCELADA).exists():
        raise ValidationError(
            f"A {nota_fiscal.documento_referencia} já possui lançamentos financeiros ativos."
        )

    categoria = (
        ContaPagar.CategoriaDespesa.NOTA_AVULSA
        if nota_fiscal.tipo_nota == nota_fiscal.TipoNota.AVULSA
        else ContaPagar.CategoriaDespesa.COMPRA
    )
    nome_origem = (
        nota_fiscal.fornecedor.nome
        if nota_fiscal.fornecedor_id
        else (nota_fiscal.descricao_avulsa or "Nota avulsa")
    )
    responsavel = usuario or nota_fiscal.usuario
    hoje = timezone.localdate()

    with transaction.atomic():
        if nota_fiscal.condicao_pagamento == nota_fiscal.CondicaoPagamento.A_VISTA:
            data_pag = nota_fiscal.data_emissao or hoje
            conta = ContaPagar.objects.create(
                descricao=f"{nota_fiscal.documento_referencia} - {nome_origem} (À vista)",
                fornecedor=nota_fiscal.fornecedor,
                nota_fiscal_entrada=nota_fiscal,
                categoria=categoria,
                documento_referencia=nota_fiscal.documento_referencia,
                numero_parcela=1,
                total_parcelas=1,
                forma_pagamento=nota_fiscal.forma_pagamento,
                valor=valor_total,
                data_emissao=nota_fiscal.data_emissao or hoje,
                data_vencimento=data_pag,
                data_pagamento=data_pag,
                status=ContaPagar.StatusConta.PAGA,
                pago_a_vista=True,
                observacao=nota_fiscal.observacao,
                usuario=responsavel,
            )
            return [conta]

        qtd_parcelas = max(1, int(nota_fiscal.quantidade_parcelas or 1))
        intervalo = max(1, int(nota_fiscal.intervalo_dias or 30))
        primeiro_venc = (
            nota_fiscal.primeiro_vencimento
            or ((nota_fiscal.data_emissao or hoje) + timedelta(days=intervalo))
        )
        valores_parcelas = _dividir_em_parcelas(valor_total, qtd_parcelas)

        contas_criadas = []
        for idx, valor_parcela in enumerate(valores_parcelas, start=1):
            vencimento = primeiro_venc + timedelta(days=intervalo * (idx - 1))
            sufixo = f" (Parcela {idx}/{qtd_parcelas})" if qtd_parcelas > 1 else ""
            conta = ContaPagar.objects.create(
                descricao=f"{nota_fiscal.documento_referencia} - {nome_origem}{sufixo}",
                fornecedor=nota_fiscal.fornecedor,
                nota_fiscal_entrada=nota_fiscal,
                categoria=categoria,
                documento_referencia=nota_fiscal.documento_referencia,
                numero_parcela=idx,
                total_parcelas=qtd_parcelas,
                forma_pagamento=nota_fiscal.forma_pagamento,
                valor=valor_parcela,
                data_emissao=nota_fiscal.data_emissao or hoje,
                data_vencimento=vencimento,
                status=ContaPagar.StatusConta.ABERTA,
                pago_a_vista=False,
                observacao=nota_fiscal.observacao,
                usuario=responsavel,
            )
            contas_criadas.append(conta)

        return contas_criadas


def _adicionar_meses(data_base: date, meses: int) -> date:
    """Adiciona N meses mantendo o dia (ajustando para o último dia do mês se necessário)."""
    total_meses = (data_base.year * 12 + (data_base.month - 1)) + meses
    ano = total_meses // 12
    mes = (total_meses % 12) + 1
    ultimo_dia = calendar.monthrange(ano, mes)[1]
    dia = min(data_base.day, ultimo_dia)
    return date(ano, mes, dia)


def criar_lancamento_avulso(
    *,
    descricao: str,
    valor: Decimal,
    fornecedor=None,
    conta_contabil=None,
    documento_referencia: str = "",
    categoria: str = ContaPagar.CategoriaDespesa.NOTA_AVULSA,
    forma_pagamento: str = ContaPagar.FormaPagamento.PIX,
    pago_a_vista: bool = False,
    data_emissao: date | None = None,
    primeiro_vencimento: date | None = None,
    data_pagamento_programado: date | None = None,
    quantidade_parcelas: int = 1,
    intervalo_dias: int = 30,
    observacao: str = "",
    usuario=None,
) -> list[ContaPagar]:
    """
    Cria lançamento(s) avulso(s) no Contas a Pagar (à vista já quitado ou parcelado)
    e registra a contabilização automática por competência (alimentando a DRE).
    """
    descricao = (descricao or "").strip()
    if not descricao:
        raise ValidationError("Informe a descrição do lançamento.")

    hoje = timezone.localdate()
    emissao = data_emissao or hoje

    with transaction.atomic():
        if pago_a_vista:
            valor_exato = valor.quantize(Decimal("0.01"))
            if valor_exato <= 0:
                raise ValidationError("O valor deve ser maior que zero.")
            conta = ContaPagar.objects.create(
                descricao=descricao,
                fornecedor=fornecedor,
                conta_contabil=conta_contabil,
                categoria=categoria,
                documento_referencia=documento_referencia.strip(),
                numero_parcela=1,
                total_parcelas=1,
                forma_pagamento=forma_pagamento,
                valor=valor_exato,
                data_emissao=emissao,
                data_vencimento=emissao,
                data_pagamento_programado=emissao,
                data_pagamento=emissao,
                status=ContaPagar.StatusConta.PAGA,
                pago_a_vista=True,
                observacao=observacao.strip(),
                usuario=usuario,
            )
            contabilizar_conta_pagar_avulsa(conta, usuario=usuario)
            return [conta]

        qtd_parcelas = max(1, int(quantidade_parcelas or 1))
        intervalo = max(1, int(intervalo_dias or 30))
        venc_inicial = primeiro_vencimento or (emissao + timedelta(days=intervalo))
        prog_inicial = data_pagamento_programado or venc_inicial
        valores = _dividir_em_parcelas(valor, qtd_parcelas)

        contas = []
        for idx, valor_parcela in enumerate(valores, start=1):
            venc = venc_inicial + timedelta(days=intervalo * (idx - 1))
            prog = prog_inicial + timedelta(days=intervalo * (idx - 1))
            desc_final = (
                f"{descricao} (Parcela {idx}/{qtd_parcelas})"
                if qtd_parcelas > 1
                else descricao
            )
            conta = ContaPagar.objects.create(
                descricao=desc_final,
                fornecedor=fornecedor,
                conta_contabil=conta_contabil,
                categoria=categoria,
                documento_referencia=documento_referencia.strip(),
                numero_parcela=idx,
                total_parcelas=qtd_parcelas,
                forma_pagamento=forma_pagamento,
                valor=valor_parcela,
                data_emissao=emissao,
                data_vencimento=venc,
                data_pagamento_programado=prog,
                status=ContaPagar.StatusConta.ABERTA,
                pago_a_vista=False,
                observacao=observacao.strip(),
                usuario=usuario,
            )
            contabilizar_conta_pagar_avulsa(conta, usuario=usuario)
            contas.append(conta)
        return contas


def criar_despesa_recorrente(
    *,
    descricao: str,
    valor_mensal: Decimal,
    quantidade_meses: int,
    primeiro_vencimento: date,
    data_pagamento_programado: date | None = None,
    fornecedor=None,
    conta_contabil=None,
    documento_referencia: str = "",
    categoria: str = ContaPagar.CategoriaDespesa.ENERGIA,
    forma_pagamento: str = ContaPagar.FormaPagamento.BOLETO,
    observacao: str = "",
    usuario=None,
) -> list[ContaPagar]:
    """
    Cadastra uma despesa mensal recorrente (ex.: água, luz, internet, aluguel)
    para N meses à frente com data de pagamento programado e competência mensal na DRE.
    """
    descricao = (descricao or "").strip()
    if not descricao:
        raise ValidationError("Informe a descrição da despesa.")

    valor_exato = Decimal(valor_mensal).quantize(Decimal("0.01"))
    if valor_exato <= 0:
        raise ValidationError("O valor mensal deve ser maior que zero.")

    if quantidade_meses < 1 or quantidade_meses > 60:
        raise ValidationError("Informe entre 1 e 60 meses para programação.")

    codigo_rec = uuid.uuid4().hex[:12]
    prog_base = data_pagamento_programado or primeiro_vencimento

    with transaction.atomic():
        contas = []
        for idx in range(quantidade_meses):
            vencimento = _adicionar_meses(primeiro_vencimento, idx)
            prog = _adicionar_meses(prog_base, idx)
            mes_ref = f"{vencimento.month:02d}/{vencimento.year}"
            conta = ContaPagar.objects.create(
                descricao=f"{descricao} ({mes_ref})",
                fornecedor=fornecedor,
                conta_contabil=conta_contabil,
                categoria=categoria,
                documento_referencia=documento_referencia.strip(),
                numero_parcela=idx + 1,
                total_parcelas=quantidade_meses,
                forma_pagamento=forma_pagamento,
                valor=valor_exato,
                data_emissao=vencimento,
                data_vencimento=vencimento,
                data_pagamento_programado=prog,
                status=ContaPagar.StatusConta.ABERTA,
                pago_a_vista=False,
                recorrente=True,
                recorrencia_codigo=codigo_rec,
                observacao=observacao.strip(),
                usuario=usuario,
            )
            contabilizar_conta_pagar_avulsa(conta, usuario=usuario)
            contas.append(conta)
        return contas


def atualizar_conta_pagar_aberta(
    conta: ContaPagar,
    *,
    valor: Decimal | None = None,
    data_vencimento: date | None = None,
    data_pagamento_programado: date | None = None,
    observacao: str | None = None,
    usuario=None,
) -> ContaPagar:
    """
    Permite ajustar valor real (ex.: conta de luz/água recebida) ou reprogramar
    data de pagamento de uma conta em aberto, sincronizando a contabilidade/DRE.
    """
    with transaction.atomic():
        conta_locked = ContaPagar.objects.select_for_update().get(pk=conta.pk)
        if conta_locked.status != ContaPagar.StatusConta.ABERTA:
            raise ValidationError(
                "Somente contas em aberto podem ter valor ou programação alterados."
            )

        alterou_contabil = False
        if valor is not None:
            novo_valor = Decimal(valor).quantize(Decimal("0.01"))
            if novo_valor <= 0:
                raise ValidationError("O valor deve ser maior que zero.")
            if novo_valor != conta_locked.valor:
                if conta_locked.nota_fiscal_entrada_id is not None:
                    raise ValidationError(
                        "Não é permitido alterar o valor de uma parcela vinculada a NF."
                    )
                conta_locked.valor = novo_valor
                alterou_contabil = True

        if data_vencimento is not None:
            if conta_locked.recorrente and data_vencimento != conta_locked.data_vencimento:
                conta_locked.data_emissao = data_vencimento
                alterou_contabil = True
            conta_locked.data_vencimento = data_vencimento

        if data_pagamento_programado is not None:
            conta_locked.data_pagamento_programado = data_pagamento_programado

        if observacao is not None:
            conta_locked.observacao = observacao.strip()

        conta_locked.save(
            update_fields=[
                "valor",
                "data_emissao",
                "data_vencimento",
                "data_pagamento_programado",
                "observacao",
                "atualizado_em",
            ]
        )

        if alterou_contabil and conta_locked.nota_fiscal_entrada_id is None:
            estornar_lancamentos_da_conta_pagar(conta_locked, usuario=usuario)
            contabilizar_conta_pagar_avulsa(conta_locked, usuario=usuario)

        return conta_locked


def baixar_conta_pagar(
    conta: ContaPagar,
    *,
    data_pagamento: date | None = None,
    forma_pagamento: str | None = None,
    usuario=None,
) -> ContaPagar:
    """Marca uma conta a pagar em aberto como paga e contabiliza a saída de caixa."""
    with transaction.atomic():
        conta_locked = ContaPagar.objects.select_for_update().get(pk=conta.pk)
        if conta_locked.status != ContaPagar.StatusConta.ABERTA:
            raise ValidationError(
                f"A conta #{conta_locked.pk} não pode ser paga pois está "
                f"com status '{conta_locked.get_status_display()}'."
            )
        conta_locked.status = ContaPagar.StatusConta.PAGA
        conta_locked.data_pagamento = data_pagamento or timezone.localdate()
        if forma_pagamento:
            conta_locked.forma_pagamento = forma_pagamento
        conta_locked.save(
            update_fields=["status", "data_pagamento", "forma_pagamento", "atualizado_em"]
        )
        contabilizar_pagamento_conta_pagar(conta_locked, usuario=usuario)
        return conta_locked


def cancelar_conta_pagar(conta: ContaPagar, *, usuario=None) -> ContaPagar:
    """Cancela uma conta a pagar avulsa e estorna seus lançamentos contábeis."""
    with transaction.atomic():
        conta_locked = ContaPagar.objects.select_for_update().get(pk=conta.pk)
        if conta_locked.status == ContaPagar.StatusConta.CANCELADA:
            raise ValidationError(f"A conta #{conta_locked.pk} já está cancelada.")
        conta_locked.status = ContaPagar.StatusConta.CANCELADA
        conta_locked.save(update_fields=["status", "atualizado_em"])
        if conta_locked.nota_fiscal_entrada_id is None:
            estornar_lancamentos_da_conta_pagar(conta_locked, usuario=usuario)
        return conta_locked


def cancelar_contas_pagar_da_nf(nota_fiscal) -> int:
    """Cancela todas as contas a pagar vinculadas a uma NF cancelada."""
    with transaction.atomic():
        return (
            ContaPagar.objects.filter(nota_fiscal_entrada=nota_fiscal)
            .exclude(status=ContaPagar.StatusConta.CANCELADA)
            .update(
                status=ContaPagar.StatusConta.CANCELADA,
                atualizado_em=timezone.now(),
            )
        )


def gerar_conta_receber_para_venda(venda, *, usuario=None) -> ContaReceber | None:
    """
    Gera o registro de Conta a Receber ao finalizar uma venda:
    - Dinheiro, PIX ou Débito: já nasce RECEBIDA (recebido_a_vista=True).
    - Crédito, Boleto ou Outros: nasce ABERTA com vencimento em 30 dias.
    """
    valor_total = venda.valor_total
    if valor_total <= 0:
        return None

    hoje = timezone.localdate()
    data_emissao = (
        timezone.localdate(venda.finalizada_em) if venda.finalizada_em else hoje
    )
    a_vista = venda.forma_pagamento in FORMAS_RECEBIMENTO_A_VISTA
    nome_cliente = venda.cliente.nome if venda.cliente_id else "Consumidor final"
    responsavel = usuario or venda.usuario

    return ContaReceber.objects.create(
        descricao=f"{venda.documento_referencia} - {nome_cliente}",
        cliente=venda.cliente,
        venda=venda,
        documento_referencia=venda.documento_referencia,
        forma_pagamento=venda.forma_pagamento,
        valor=valor_total,
        data_emissao=data_emissao,
        data_vencimento=data_emissao if a_vista else (data_emissao + timedelta(days=30)),
        data_recebimento=data_emissao if a_vista else None,
        status=(
            ContaReceber.StatusConta.RECEBIDA
            if a_vista
            else ContaReceber.StatusConta.ABERTA
        ),
        recebido_a_vista=a_vista,
        observacao=venda.observacao,
        usuario=responsavel,
    )


def baixar_conta_receber(
    conta: ContaReceber,
    *,
    data_recebimento: date | None = None,
    usuario=None,
) -> ContaReceber:
    """Marca uma conta a receber em aberto como recebida e contabiliza a entrada no caixa."""
    with transaction.atomic():
        conta_locked = ContaReceber.objects.select_for_update().get(pk=conta.pk)
        if conta_locked.status != ContaReceber.StatusConta.ABERTA:
            raise ValidationError(
                f"A conta a receber #{conta_locked.pk} não pode ser baixada pois está "
                f"com status '{conta_locked.get_status_display()}'."
            )
        conta_locked.status = ContaReceber.StatusConta.RECEBIDA
        conta_locked.data_recebimento = data_recebimento or timezone.localdate()
        conta_locked.save(
            update_fields=["status", "data_recebimento", "atualizado_em"]
        )
        contabilizar_recebimento_conta_receber(conta_locked, usuario=usuario)
        return conta_locked


def cancelar_contas_receber_da_venda(venda) -> int:
    """Cancela contas a receber vinculadas a uma venda cancelada."""
    with transaction.atomic():
        return (
            ContaReceber.objects.filter(venda=venda)
            .exclude(status=ContaReceber.StatusConta.CANCELADA)
            .update(
                status=ContaReceber.StatusConta.CANCELADA,
                atualizado_em=timezone.now(),
            )
        )


FORMAS_PDV_ORDEM = [
    ContaPagar.FormaPagamento.PIX,
    ContaPagar.FormaPagamento.DINHEIRO,
    ContaPagar.FormaPagamento.DEBITO,
    ContaPagar.FormaPagamento.CREDITO,
]


def gerar_relatorio_recebimentos(data_inicio: date, data_fim: date) -> dict:
    """
    Consolida as vendas do PDV e os recebimentos efetivos no Financeiro no
    período [data_inicio, data_fim], quebrados por forma de pagamento
    (PIX, Dinheiro, Cartão de Débito, Cartão de Crédito e demais formas).
    """
    contas_emitidas = list(
        ContaReceber.objects.select_related("cliente", "venda", "usuario")
        .filter(data_emissao__range=(data_inicio, data_fim))
        .exclude(status=ContaReceber.StatusConta.CANCELADA)
        .order_by("-criado_em", "-id")
    )
    contas_recebidas = list(
        ContaReceber.objects.select_related("cliente", "venda", "usuario")
        .filter(
            status=ContaReceber.StatusConta.RECEBIDA,
            data_recebimento__range=(data_inicio, data_fim),
        )
        .order_by("-data_recebimento", "-id")
    )

    rotulos = dict(ContaPagar.FormaPagamento.choices)
    formas_presentes = list(FORMAS_PDV_ORDEM)
    for c in contas_emitidas + contas_recebidas:
        if c.forma_pagamento not in formas_presentes:
            formas_presentes.append(c.forma_pagamento)

    resumo_map = {
        forma: {
            "codigo": forma,
            "rotulo": rotulos.get(forma, forma),
            "qtd_vendas": 0,
            "total_vendido": Decimal("0.00"),
            "qtd_recebimentos": 0,
            "total_recebido": Decimal("0.00"),
            "total_a_receber": Decimal("0.00"),
        }
        for forma in formas_presentes
    }

    total_vendido = Decimal("0.00")
    total_a_receber_periodo = Decimal("0.00")
    for c in contas_emitidas:
        row = resumo_map[c.forma_pagamento]
        row["qtd_vendas"] += 1
        row["total_vendido"] += c.valor
        total_vendido += c.valor
        if c.status == ContaReceber.StatusConta.ABERTA:
            row["total_a_receber"] += c.valor
            total_a_receber_periodo += c.valor

    total_recebido = Decimal("0.00")
    total_recebido_a_vista = Decimal("0.00")
    total_recebido_baixas_anteriores = Decimal("0.00")
    for c in contas_recebidas:
        row = resumo_map[c.forma_pagamento]
        row["qtd_recebimentos"] += 1
        row["total_recebido"] += c.valor
        total_recebido += c.valor
        if c.recebido_a_vista and data_inicio <= c.data_emissao <= data_fim:
            total_recebido_a_vista += c.valor
        else:
            total_recebido_baixas_anteriores += c.valor

    por_forma = []
    for forma in formas_presentes:
        row = resumo_map[forma]
        row["total_vendido"] = row["total_vendido"].quantize(Decimal("0.01"))
        row["total_recebido"] = row["total_recebido"].quantize(Decimal("0.01"))
        row["total_a_receber"] = row["total_a_receber"].quantize(Decimal("0.01"))
        if total_vendido > 0:
            row["pct_vendido"] = (
                (row["total_vendido"] / total_vendido) * Decimal("100")
            ).quantize(Decimal("0.01"))
        else:
            row["pct_vendido"] = Decimal("0.00")
        if total_recebido > 0:
            row["pct_recebido"] = (
                (row["total_recebido"] / total_recebido) * Decimal("100")
            ).quantize(Decimal("0.01"))
        else:
            row["pct_recebido"] = Decimal("0.00")
        por_forma.append(row)

    qtd_vendas = len(contas_emitidas)
    ticket_medio = (
        (total_vendido / Decimal(qtd_vendas)).quantize(Decimal("0.01"))
        if qtd_vendas > 0
        else Decimal("0.00")
    )

    return {
        "data_inicio": data_inicio,
        "data_fim": data_fim,
        "eh_dia_unico": data_inicio == data_fim,
        "qtd_vendas": qtd_vendas,
        "ticket_medio": ticket_medio,
        "total_vendido": total_vendido.quantize(Decimal("0.01")),
        "total_recebido": total_recebido.quantize(Decimal("0.01")),
        "total_recebido_a_vista": total_recebido_a_vista.quantize(Decimal("0.01")),
        "total_recebido_baixas_anteriores": total_recebido_baixas_anteriores.quantize(
            Decimal("0.01")
        ),
        "total_a_receber_periodo": total_a_receber_periodo.quantize(Decimal("0.01")),
        "por_forma": por_forma,
        "contas_emitidas": contas_emitidas,
        "contas_recebidas": contas_recebidas,
    }


def criar_conta_bancaria(
    *,
    nome: str,
    banco: str = "",
    agencia: str = "",
    numero_conta: str = "",
    tipo: str = ContaBancaria.TipoConta.CORRENTE,
    saldo_inicial: Decimal = Decimal("0.00"),
    padrao: bool = False,
) -> ContaBancaria:
    """Cadastra uma conta bancária/caixa inicializando o saldo atual com o saldo inicial."""
    nome = (nome or "").strip()
    if not nome:
        raise ValidationError("Informe o nome da conta bancária.")
    if tipo not in ContaBancaria.TipoConta.values:
        raise ValidationError("Tipo de conta bancária inválido.")

    saldo = Decimal(saldo_inicial).quantize(Decimal("0.01"))
    with transaction.atomic():
        if padrao:
            ContaBancaria.objects.filter(padrao=True).update(padrao=False)
        return ContaBancaria.objects.create(
            nome=nome,
            banco=banco.strip(),
            agencia=agencia.strip(),
            numero_conta=numero_conta.strip(),
            tipo=tipo,
            saldo_inicial=saldo,
            saldo_atual=saldo,
            padrao=padrao,
        )


def registrar_movimento_bancario(
    *,
    conta_bancaria: ContaBancaria,
    tipo: str,
    valor: Decimal,
    descricao: str,
    data_movimento: date | None = None,
    documento: str = "",
    observacao: str = "",
    usuario=None,
) -> MovimentoBancario:
    """Registra uma entrada ou saída no extrato bancário e atualiza o saldo da conta."""
    descricao = (descricao or "").strip()
    if not descricao:
        raise ValidationError("Informe a descrição do movimento bancário.")
    if tipo not in MovimentoBancario.TipoMovimento.values:
        raise ValidationError("Tipo de movimento bancário inválido.")

    valor_q = Decimal(valor).quantize(Decimal("0.01"))
    if valor_q <= 0:
        raise ValidationError("O valor do movimento deve ser maior que zero.")

    with transaction.atomic():
        conta = ContaBancaria.objects.select_for_update().get(pk=conta_bancaria.pk)
        mov = MovimentoBancario.objects.create(
            conta_bancaria=conta,
            tipo=tipo,
            data_movimento=data_movimento or timezone.localdate(),
            descricao=descricao,
            documento=documento.strip(),
            valor=valor_q,
            observacao=observacao.strip(),
            usuario=usuario,
        )
        delta = valor_q if tipo == MovimentoBancario.TipoMovimento.ENTRADA else -valor_q
        conta.saldo_atual = (conta.saldo_atual + delta).quantize(Decimal("0.01"))
        conta.save(update_fields=["saldo_atual", "atualizado_em"])
        return mov


def excluir_movimento_bancario(movimento: MovimentoBancario) -> None:
    """Exclui um movimento não conciliado e reverte o impacto no saldo da conta."""
    with transaction.atomic():
        conta = ContaBancaria.objects.select_for_update().get(
            pk=movimento.conta_bancaria_id
        )
        mov = MovimentoBancario.objects.select_for_update().get(pk=movimento.pk)
        if mov.conciliado:
            raise ValidationError(
                "Desconcilie o movimento antes de excluí-lo do extrato."
            )
        delta_reverso = (
            -mov.valor
            if mov.tipo == MovimentoBancario.TipoMovimento.ENTRADA
            else mov.valor
        )
        mov.delete()
        conta.saldo_atual = (conta.saldo_atual + delta_reverso).quantize(Decimal("0.01"))
        conta.save(update_fields=["saldo_atual", "atualizado_em"])


def conciliar_movimento_com_conta_pagar(
    movimento: MovimentoBancario,
    conta_pagar: ContaPagar,
    *,
    usuario=None,
) -> MovimentoBancario:
    """
    Concilia uma SAÍDA bancária com uma Conta a Pagar.
    Se a conta ainda estiver em aberto, realiza a baixa automática na data do movimento.
    """
    with transaction.atomic():
        mov = (
            MovimentoBancario.objects.select_for_update(of=("self",))
            .select_related("conta_bancaria")
            .get(pk=movimento.pk)
        )
        if mov.conciliado:
            raise ValidationError("Este movimento bancário já está conciliado.")
        if mov.tipo != MovimentoBancario.TipoMovimento.SAIDA:
            raise ValidationError(
                "Apenas movimentos de SAÍDA podem ser conciliados com Contas a Pagar."
            )

        conta = ContaPagar.objects.select_for_update().get(pk=conta_pagar.pk)
        if conta.status == ContaPagar.StatusConta.CANCELADA:
            raise ValidationError("Não é possível conciliar com uma conta cancelada.")
        if conta.valor != mov.valor:
            raise ValidationError(
                f"Valor divergente: movimento R$ {mov.valor:.2f} vs "
                f"conta a pagar R$ {conta.valor:.2f}."
            )
        if MovimentoBancario.objects.filter(
            conta_pagar=conta, conciliado=True
        ).exists():
            raise ValidationError(
                "Esta conta a pagar já está conciliada com outro movimento bancário."
            )

        if conta.status == ContaPagar.StatusConta.ABERTA:
            conta = baixar_conta_pagar(
                conta,
                data_pagamento=mov.data_movimento,
                usuario=usuario,
            )

        if conta.conta_bancaria_id != mov.conta_bancaria_id:
            conta.conta_bancaria = mov.conta_bancaria
            conta.save(update_fields=["conta_bancaria", "atualizado_em"])

        mov.conta_pagar = conta
        mov.conciliado = True
        mov.conciliado_em = timezone.now()
        mov.save(update_fields=["conta_pagar", "conciliado", "conciliado_em"])
        return mov


def conciliar_movimento_com_conta_receber(
    movimento: MovimentoBancario,
    conta_receber: ContaReceber,
    *,
    usuario=None,
) -> MovimentoBancario:
    """
    Concilia uma ENTRADA bancária com uma Conta a Receber.
    Se a conta ainda estiver em aberto, realiza a baixa automática na data do movimento.
    """
    with transaction.atomic():
        mov = (
            MovimentoBancario.objects.select_for_update(of=("self",))
            .select_related("conta_bancaria")
            .get(pk=movimento.pk)
        )
        if mov.conciliado:
            raise ValidationError("Este movimento bancário já está conciliado.")
        if mov.tipo != MovimentoBancario.TipoMovimento.ENTRADA:
            raise ValidationError(
                "Apenas movimentos de ENTRADA podem ser conciliados com Contas a Receber."
            )

        conta = ContaReceber.objects.select_for_update().get(pk=conta_receber.pk)
        if conta.status == ContaReceber.StatusConta.CANCELADA:
            raise ValidationError("Não é possível conciliar com uma conta cancelada.")
        if conta.valor != mov.valor:
            raise ValidationError(
                f"Valor divergente: movimento R$ {mov.valor:.2f} vs "
                f"conta a receber R$ {conta.valor:.2f}."
            )
        if MovimentoBancario.objects.filter(
            conta_receber=conta, conciliado=True
        ).exists():
            raise ValidationError(
                "Esta conta a receber já está conciliada com outro movimento bancário."
            )

        if conta.status == ContaReceber.StatusConta.ABERTA:
            conta = baixar_conta_receber(
                conta,
                data_recebimento=mov.data_movimento,
                usuario=usuario,
            )

        if conta.conta_bancaria_id != mov.conta_bancaria_id:
            conta.conta_bancaria = mov.conta_bancaria
            conta.save(update_fields=["conta_bancaria", "atualizado_em"])

        mov.conta_receber = conta
        mov.conciliado = True
        mov.conciliado_em = timezone.now()
        mov.save(update_fields=["conta_receber", "conciliado", "conciliado_em"])
        return mov


def conciliar_movimento_direto_dre(
    movimento: MovimentoBancario,
    *,
    conta_contabil,
    usuario=None,
) -> MovimentoBancario:
    """
    Concilia um lançamento avulso do extrato (ex.: tarifa bancária, juros,
    rendimento de aplicação) gerando diretamente o lançamento contábil na DRE.
    """
    with transaction.atomic():
        mov = (
            MovimentoBancario.objects.select_for_update(of=("self",))
            .select_related("conta_bancaria")
            .get(pk=movimento.pk)
        )
        if mov.conciliado:
            raise ValidationError("Este movimento bancário já está conciliado.")

        conta_caixa = obter_conta(COD_CAIXA_BANCOS)
        if mov.tipo == MovimentoBancario.TipoMovimento.SAIDA:
            partidas = [
                (conta_contabil, PartidaContabil.TipoPartida.DEBITO, mov.valor),
                (conta_caixa, PartidaContabil.TipoPartida.CREDITO, mov.valor),
            ]
        else:
            partidas = [
                (conta_caixa, PartidaContabil.TipoPartida.DEBITO, mov.valor),
                (conta_contabil, PartidaContabil.TipoPartida.CREDITO, mov.valor),
            ]

        registrar_lancamento(
            data_competencia=mov.data_movimento,
            historico=f"Conciliação bancária ({mov.conta_bancaria.nome}): {mov.descricao}",
            documento_referencia=mov.documento,
            origem=LancamentoContabil.OrigemLancamento.MANUAL,
            usuario=usuario or mov.usuario,
            partidas=partidas,
        )

        mov.conciliado = True
        mov.conciliado_em = timezone.now()
        obs_extra = f"Conciliado direto na DRE ({conta_contabil.codigo} - {conta_contabil.nome})."
        mov.observacao = f"{mov.observacao} {obs_extra}".strip()
        mov.save(update_fields=["conciliado", "conciliado_em", "observacao"])
        return mov


def desconciliar_movimento(movimento: MovimentoBancario) -> MovimentoBancario:
    """Remove o vínculo de conciliação de um movimento bancário."""
    with transaction.atomic():
        mov = MovimentoBancario.objects.select_for_update().get(pk=movimento.pk)
        if not mov.conciliado:
            raise ValidationError("Este movimento não está conciliado.")
        mov.conciliado = False
        mov.conciliado_em = None
        mov.conta_pagar = None
        mov.conta_receber = None
        mov.save(
            update_fields=[
                "conciliado",
                "conciliado_em",
                "conta_pagar",
                "conta_receber",
            ]
        )
        return mov


def _parse_data_extrato(texto: str) -> date:
    texto = (texto or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(texto, fmt).date()
        except ValueError:
            continue
    raise ValidationError(f"Data inválida no extrato: '{texto}'. Use DD/MM/AAAA ou AAAA-MM-DD.")


def importar_extrato_csv(
    conta_bancaria: ContaBancaria,
    conteudo_csv: str,
    *,
    usuario=None,
) -> list[MovimentoBancario]:
    """
    Importa linhas de extrato CSV para conciliação.
    Aceita delimitador ';' ou ',' nos formatos:
      - data;descricao;valor[;documento]  (valor positivo = Entrada, negativo = Saída)
      - data;descricao;tipo;valor[;documento]  (tipo = E/S ou Entrada/Saida)
    """
    linhas_texto = [ln for ln in (conteudo_csv or "").splitlines() if ln.strip()]
    if not linhas_texto:
        raise ValidationError("Informe ao menos uma linha no extrato CSV.")

    delimitador = ";" if ";" in linhas_texto[0] else ","
    leitor = csv.reader(io.StringIO("\n".join(linhas_texto)), delimiter=delimitador)

    movimentos_criados = []
    with transaction.atomic():
        for idx, cols in enumerate(leitor, start=1):
            cols = [c.strip() for c in cols]
            if not any(cols):
                continue
            # Pula cabeçalho comum
            if idx == 1 and cols[0].lower() in ("data", "date", "dt"):
                continue
            if len(cols) < 3:
                raise ValidationError(
                    f"Linha {idx}: informe ao menos Data, Descrição e Valor."
                )

            data_mov = _parse_data_extrato(cols[0])
            descricao = cols[1]
            documento = ""

            # Detecta formato com coluna de tipo explícita vs valor com sinal
            col2_upper = cols[2].upper()
            if len(cols) >= 4 and col2_upper in ("E", "S", "ENTRADA", "SAIDA", "SAÍDA", "C", "D"):
                tipo = (
                    MovimentoBancario.TipoMovimento.ENTRADA
                    if col2_upper in ("E", "ENTRADA", "C")
                    else MovimentoBancario.TipoMovimento.SAIDA
                )
                valor_str = cols[3]
                documento = cols[4] if len(cols) >= 5 else ""
            else:
                valor_str = cols[2]
                documento = cols[3] if len(cols) >= 4 else ""
                tipo = None

            valor_limpo = (
                valor_str.replace("R$", "").replace(" ", "").strip()
            )
            if "," in valor_limpo and "." in valor_limpo:
                valor_limpo = valor_limpo.replace(".", "").replace(",", ".")
            else:
                valor_limpo = valor_limpo.replace(",", ".")

            try:
                valor_num = Decimal(valor_limpo)
            except InvalidOperation as exc:
                raise ValidationError(
                    f"Linha {idx}: valor inválido '{valor_str}'."
                ) from exc

            if valor_num == 0:
                continue

            if tipo is None:
                tipo = (
                    MovimentoBancario.TipoMovimento.ENTRADA
                    if valor_num > 0
                    else MovimentoBancario.TipoMovimento.SAIDA
                )

            mov = registrar_movimento_bancario(
                conta_bancaria=conta_bancaria,
                tipo=tipo,
                valor=abs(valor_num),
                descricao=descricao,
                data_movimento=data_mov,
                documento=documento,
                usuario=usuario,
            )
            movimentos_criados.append(mov)

    if not movimentos_criados:
        raise ValidationError("Nenhum movimento válido encontrado no CSV.")
    return movimentos_criados

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from contabil.services import contabilizar_venda, estornar_lancamentos_da_venda
from estoque.models import MovimentacaoEstoque
from estoque.services import estornar_movimentacao, registrar_movimentacao
from financeiro.services import (
    cancelar_contas_receber_da_venda,
    gerar_conta_receber_para_venda,
)

from .models import CaixaPDV, ItemVenda, MovimentoCaixaPDV, Venda


def obter_caixa_aberto() -> CaixaPDV | None:
    return (
        CaixaPDV.objects.select_related("operador")
        .filter(status=CaixaPDV.StatusCaixa.ABERTO)
        .order_by("-aberto_em", "-id")
        .first()
    )


def abrir_caixa_pdv(
    *,
    valor_abertura: Decimal = Decimal("0.00"),
    observacao: str = "",
    operador=None,
) -> CaixaPDV:
    """Abre um novo turno/caixa do PDV, garantindo que não exista outro aberto."""
    valor = Decimal(valor_abertura).quantize(Decimal("0.01"))
    if valor < 0:
        raise ValidationError("O valor de abertura não pode ser negativo.")

    with transaction.atomic():
        if CaixaPDV.objects.select_for_update().filter(
            status=CaixaPDV.StatusCaixa.ABERTO
        ).exists():
            raise ValidationError(
                "Já existe um caixa aberto no PDV. Feche o caixa atual antes de abrir outro."
            )
        return CaixaPDV.objects.create(
            status=CaixaPDV.StatusCaixa.ABERTO,
            operador=operador,
            valor_abertura=valor,
            observacao_abertura=(observacao or "").strip(),
        )


def calcular_resumo_caixa(caixa: CaixaPDV) -> dict:
    """Calcula os totais de vendas por modalidade, sangrias, suprimentos e conferência."""
    vendas_finalizadas = list(
        caixa.vendas.select_related("cliente", "usuario")
        .prefetch_related("itens__produto")
        .filter(status=Venda.StatusVenda.FINALIZADA)
        .order_by("-finalizada_em", "-id")
    )
    movimentos = list(
        caixa.movimentos.select_related("usuario").order_by("-criado_em", "-id")
    )

    vendas_dinheiro = Decimal("0.00")
    vendas_pix = Decimal("0.00")
    vendas_debito = Decimal("0.00")
    vendas_credito = Decimal("0.00")
    vendas_outros = Decimal("0.00")

    qtd_dinheiro = qtd_pix = qtd_debito = qtd_credito = qtd_outros = 0

    for v in vendas_finalizadas:
        total = v.valor_total
        if v.forma_pagamento == Venda.FormaPagamento.DINHEIRO:
            vendas_dinheiro += total
            qtd_dinheiro += 1
        elif v.forma_pagamento == Venda.FormaPagamento.PIX:
            vendas_pix += total
            qtd_pix += 1
        elif v.forma_pagamento == Venda.FormaPagamento.DEBITO:
            vendas_debito += total
            qtd_debito += 1
        elif v.forma_pagamento == Venda.FormaPagamento.CREDITO:
            vendas_credito += total
            qtd_credito += 1
        else:
            vendas_outros += total
            qtd_outros += 1

    total_sangrias = sum(
        (
            m.valor
            for m in movimentos
            if m.tipo == MovimentoCaixaPDV.TipoMovimento.SANGRIA
        ),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    total_suprimentos = sum(
        (
            m.valor
            for m in movimentos
            if m.tipo == MovimentoCaixaPDV.TipoMovimento.SUPRIMENTO
        ),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))

    esperado_dinheiro = (
        caixa.valor_abertura + vendas_dinheiro + total_suprimentos - total_sangrias
    ).quantize(Decimal("0.01"))
    esperado_pix = vendas_pix.quantize(Decimal("0.01"))
    esperado_debito = vendas_debito.quantize(Decimal("0.01"))
    esperado_credito = vendas_credito.quantize(Decimal("0.01"))
    total_vendas = (
        vendas_dinheiro + vendas_pix + vendas_debito + vendas_credito + vendas_outros
    ).quantize(Decimal("0.01"))
    total_esperado = (
        esperado_dinheiro + esperado_pix + esperado_debito + esperado_credito
    ).quantize(Decimal("0.01"))

    dif_dinheiro = (
        (caixa.conferido_dinheiro - esperado_dinheiro).quantize(Decimal("0.01"))
        if caixa.conferido_dinheiro is not None
        else None
    )
    dif_pix = (
        (caixa.conferido_pix - esperado_pix).quantize(Decimal("0.01"))
        if caixa.conferido_pix is not None
        else None
    )
    dif_debito = (
        (caixa.conferido_debito - esperado_debito).quantize(Decimal("0.01"))
        if caixa.conferido_debito is not None
        else None
    )
    dif_credito = (
        (caixa.conferido_credito - esperado_credito).quantize(Decimal("0.01"))
        if caixa.conferido_credito is not None
        else None
    )
    total_conferido = (
        (
            caixa.conferido_dinheiro
            + caixa.conferido_pix
            + caixa.conferido_debito
            + caixa.conferido_credito
        ).quantize(Decimal("0.01"))
        if all(
            x is not None
            for x in (
                caixa.conferido_dinheiro,
                caixa.conferido_pix,
                caixa.conferido_debito,
                caixa.conferido_credito,
            )
        )
        else None
    )

    return {
        "caixa": caixa,
        "vendas": vendas_finalizadas,
        "movimentos": movimentos,
        "qtd_vendas": len(vendas_finalizadas),
        "total_vendas": total_vendas,
        "vendas_dinheiro": vendas_dinheiro.quantize(Decimal("0.01")),
        "vendas_pix": vendas_pix.quantize(Decimal("0.01")),
        "vendas_debito": vendas_debito.quantize(Decimal("0.01")),
        "vendas_credito": vendas_credito.quantize(Decimal("0.01")),
        "vendas_outros": vendas_outros.quantize(Decimal("0.01")),
        "qtd_dinheiro": qtd_dinheiro,
        "qtd_pix": qtd_pix,
        "qtd_debito": qtd_debito,
        "qtd_credito": qtd_credito,
        "qtd_outros": qtd_outros,
        "total_sangrias": total_sangrias,
        "total_suprimentos": total_suprimentos,
        "esperado_dinheiro": esperado_dinheiro,
        "esperado_pix": esperado_pix,
        "esperado_debito": esperado_debito,
        "esperado_credito": esperado_credito,
        "total_esperado": total_esperado,
        "total_conferido": total_conferido,
        "dif_dinheiro": dif_dinheiro,
        "dif_pix": dif_pix,
        "dif_debito": dif_debito,
        "dif_credito": dif_credito,
    }


def registrar_movimento_caixa(
    caixa: CaixaPDV,
    *,
    tipo: str,
    valor: Decimal,
    motivo: str,
    usuario=None,
) -> MovimentoCaixaPDV:
    """Registra sangria (retirada) ou suprimento (reforço de troco) no caixa aberto."""
    motivo = (motivo or "").strip()
    if not motivo:
        raise ValidationError("Informe o motivo da sangria ou suprimento.")
    if tipo not in MovimentoCaixaPDV.TipoMovimento.values:
        raise ValidationError("Tipo de movimento de caixa inválido.")

    valor_q = Decimal(valor).quantize(Decimal("0.01"))
    if valor_q <= 0:
        raise ValidationError("O valor deve ser maior que zero.")

    with transaction.atomic():
        caixa_locked = CaixaPDV.objects.select_for_update().get(pk=caixa.pk)
        if caixa_locked.status != CaixaPDV.StatusCaixa.ABERTO:
            raise ValidationError(
                "Não é possível lançar sangria ou suprimento em um caixa já fechado."
            )

        if tipo == MovimentoCaixaPDV.TipoMovimento.SANGRIA:
            resumo = calcular_resumo_caixa(caixa_locked)
            if valor_q > resumo["esperado_dinheiro"]:
                raise ValidationError(
                    f"Saldo insuficiente em dinheiro na gaveta para sangria. "
                    f"Disponível: R$ {resumo['esperado_dinheiro']:.2f}."
                )

        return MovimentoCaixaPDV.objects.create(
            caixa=caixa_locked,
            tipo=tipo,
            valor=valor_q,
            motivo=motivo,
            usuario=usuario,
        )


def fechar_caixa_pdv(
    caixa: CaixaPDV,
    *,
    conferido_dinheiro: Decimal,
    conferido_pix: Decimal,
    conferido_debito: Decimal,
    conferido_credito: Decimal,
    observacao: str = "",
    usuario=None,
) -> CaixaPDV:
    """Realiza o fechamento do caixa do PDV gravando conferência e eventuais diferenças."""
    conf_din = Decimal(conferido_dinheiro).quantize(Decimal("0.01"))
    conf_pix = Decimal(conferido_pix).quantize(Decimal("0.01"))
    conf_deb = Decimal(conferido_debito).quantize(Decimal("0.01"))
    conf_cre = Decimal(conferido_credito).quantize(Decimal("0.01"))

    if any(v < 0 for v in (conf_din, conf_pix, conf_deb, conf_cre)):
        raise ValidationError("Os valores conferidos não podem ser negativos.")

    with transaction.atomic():
        caixa_locked = CaixaPDV.objects.select_for_update().get(pk=caixa.pk)
        if caixa_locked.status != CaixaPDV.StatusCaixa.ABERTO:
            raise ValidationError(f"O Caixa #{caixa_locked.pk} já está fechado.")

        resumo = calcular_resumo_caixa(caixa_locked)

        caixa_locked.esperado_dinheiro = resumo["esperado_dinheiro"]
        caixa_locked.esperado_pix = resumo["esperado_pix"]
        caixa_locked.esperado_debito = resumo["esperado_debito"]
        caixa_locked.esperado_credito = resumo["esperado_credito"]
        caixa_locked.total_sangrias = resumo["total_sangrias"]
        caixa_locked.total_suprimentos = resumo["total_suprimentos"]

        caixa_locked.conferido_dinheiro = conf_din
        caixa_locked.conferido_pix = conf_pix
        caixa_locked.conferido_debito = conf_deb
        caixa_locked.conferido_credito = conf_cre

        total_conferido = conf_din + conf_pix + conf_deb + conf_cre
        caixa_locked.diferenca_total = (
            total_conferido - resumo["total_esperado"]
        ).quantize(Decimal("0.01"))

        caixa_locked.observacao_fechamento = (observacao or "").strip()
        caixa_locked.status = CaixaPDV.StatusCaixa.FECHADO
        caixa_locked.fechado_em = timezone.now()
        caixa_locked.fechado_por = usuario or caixa_locked.operador
        caixa_locked.save()
        return caixa_locked


def finalizar_venda(venda: Venda, *, usuario=None) -> Venda:
    """
    Finaliza a venda, dá baixa atômica no estoque, gera o lançamento no
    Contas a Receber e contabiliza Receita, Descontos e CMV na DRE.
    """
    with transaction.atomic():
        venda_locked = (
            Venda.objects.select_for_update(of=("self",))
            .select_related("cliente")
            .get(pk=venda.pk)
        )

        if venda_locked.status != Venda.StatusVenda.ABERTA:
            raise ValidationError(
                f"A venda #{venda_locked.pk} não pode ser finalizada pois está "
                f"com status '{venda_locked.get_status_display()}'."
            )

        itens = list(venda_locked.itens.select_related("produto").order_by("id"))
        if not itens:
            raise ValidationError(
                "Adicione ao menos um item antes de finalizar a venda."
            )

        subtotal = Decimal("0.00")
        for item in itens:
            if item.preco_unitario is None:
                item.preco_unitario = item.produto.preco_venda
            subtotal += item.subtotal

        if venda_locked.desconto > subtotal:
            raise ValidationError(
                "O desconto não pode ser maior que o subtotal dos itens da venda."
            )

        responsavel = usuario or venda_locked.usuario
        cliente_desc = (
            f" - Cliente: {venda_locked.cliente.nome}"
            if venda_locked.cliente_id
            else ""
        )

        for item in itens:
            movimentacao = registrar_movimentacao(
                produto=item.produto,
                tipo=MovimentacaoEstoque.TipoMovimentacao.SAIDA,
                motivo=MovimentacaoEstoque.MotivoMovimentacao.VENDA,
                quantidade=item.quantidade,
                custo_unitario=item.produto.preco_custo,
                documento_referencia=venda_locked.documento_referencia,
                observacao=(
                    f"Baixa por {venda_locked.documento_referencia}{cliente_desc}"
                ),
                usuario=responsavel,
            )
            item.movimentacao_estoque = movimentacao
            item.save(update_fields=["preco_unitario", "movimentacao_estoque"])

        venda_locked.status = Venda.StatusVenda.FINALIZADA
        venda_locked.finalizada_em = timezone.now()
        campos_venda = ["status", "finalizada_em", "atualizado_em"]
        if venda_locked.caixa_id is None:
            caixa_aberto = obter_caixa_aberto()
            if caixa_aberto is not None:
                venda_locked.caixa = caixa_aberto
                campos_venda.append("caixa")
        if responsavel and venda_locked.usuario_id is None:
            venda_locked.usuario = responsavel
            campos_venda.append("usuario")
        venda_locked.save(update_fields=campos_venda)

        conta_receber = gerar_conta_receber_para_venda(
            venda_locked,
            usuario=responsavel,
        )
        contabilizar_venda(
            venda_locked,
            conta_receber=conta_receber,
            usuario=responsavel,
        )
        return venda_locked


def cancelar_venda(
    venda: Venda,
    *,
    usuario=None,
    observacao: str = "",
) -> Venda:
    """
    Cancela a venda e, se já finalizada, estorna automaticamente o estoque,
    cancela o Contas a Receber e estorna os lançamentos contábeis da DRE.
    """
    with transaction.atomic():
        venda_locked = Venda.objects.select_for_update().get(pk=venda.pk)

        if venda_locked.status == Venda.StatusVenda.CANCELADA:
            raise ValidationError(f"A venda #{venda_locked.pk} já está cancelada.")

        if venda_locked.status == Venda.StatusVenda.FINALIZADA:
            itens = list(
                venda_locked.itens.select_related("movimentacao_estoque").order_by("id")
            )
            texto_obs = observacao.strip() or (
                f"Estorno por cancelamento da {venda_locked.documento_referencia}."
            )
            for item in itens:
                if item.movimentacao_estoque_id:
                    estornar_movimentacao(
                        item.movimentacao_estoque,
                        usuario=usuario or venda_locked.usuario,
                        observacao=texto_obs,
                    )

            cancelar_contas_receber_da_venda(venda_locked)
            estornar_lancamentos_da_venda(
                venda_locked,
                usuario=usuario or venda_locked.usuario,
            )

        venda_locked.status = Venda.StatusVenda.CANCELADA
        venda_locked.save(update_fields=["status", "atualizado_em"])
        return venda_locked


def registrar_venda_pdv(
    *,
    itens_payload: list[tuple],
    cliente=None,
    forma_pagamento: str = Venda.FormaPagamento.PIX,
    desconto: Decimal = Decimal("0.00"),
    observacao: str = "",
    acao: str = "finalizar",
    usuario=None,
    codigo_offline: str | None = None,
    criado_offline_em=None,
) -> tuple[Venda, bool]:
    """
    Registra uma venda vinda do PDV (online ou fila offline) de forma atômica e
    idempotente usando `codigo_offline`.

    Retorna `(venda, ja_existia)`.
    """
    codigo = (codigo_offline or "").strip() or None
    if codigo and len(codigo) > 64:
        raise ValidationError("Código de sincronização offline inválido.")

    if codigo:
        existente = Venda.objects.filter(codigo_offline=codigo).first()
        if existente is not None:
            return existente, True

    if desconto < 0:
        raise ValidationError("O desconto não pode ser negativo.")

    if forma_pagamento not in Venda.FormaPagamento.values:
        raise ValidationError("Forma de pagamento inválida.")

    if acao not in ("finalizar", "rascunho"):
        raise ValidationError("Ação da venda inválida.")

    if not itens_payload:
        raise ValidationError("Adicione ao menos um produto ao carrinho da venda.")

    try:
        with transaction.atomic():
            if codigo:
                existente = (
                    Venda.objects.select_for_update()
                    .filter(codigo_offline=codigo)
                    .first()
                )
                if existente is not None:
                    return existente, True

            venda = Venda.objects.create(
                cliente=cliente,
                forma_pagamento=forma_pagamento,
                desconto=desconto,
                observacao=(observacao or "").strip(),
                usuario=usuario,
                codigo_offline=codigo,
                criado_offline_em=criado_offline_em,
            )
            for produto, quantidade, preco_unitario in itens_payload:
                ItemVenda.objects.create(
                    venda=venda,
                    produto=produto,
                    quantidade=quantidade,
                    preco_unitario=preco_unitario,
                )

            if acao == "finalizar":
                venda = finalizar_venda(venda, usuario=usuario)
            return venda, False
    except IntegrityError:
        if codigo:
            existente = Venda.objects.filter(codigo_offline=codigo).first()
            if existente is not None:
                return existente, True
        raise


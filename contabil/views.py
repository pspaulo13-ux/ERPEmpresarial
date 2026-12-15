import calendar
from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import ContaContabil, LancamentoContabil, PartidaContabil
from .services import (
    MESES_PT,
    estornar_lancamento,
    garantir_plano_contas_padrao,
    gerar_dre,
    gerar_dre_anual,
    gerar_dre_mensal,
    registrar_lancamento,
)


def _intervalo_mes(ano: int, mes: int) -> tuple[date, date]:
    ultimo_dia = calendar.monthrange(ano, mes)[1]
    return date(ano, mes, 1), date(ano, mes, ultimo_dia)


def _anos_disponiveis(ano_selecionado: int, ano_atual: int) -> list[int]:
    anos_banco = {
        d.year for d in LancamentoContabil.objects.dates("data_competencia", "year")
    }
    anos = anos_banco | {ano_atual - 1, ano_atual, ano_atual + 1, ano_selecionado}
    return sorted(anos, reverse=True)


@login_required
def dre_view(request):
    hoje = timezone.localdate()
    modo = request.GET.get("modo", "").strip()
    if modo not in ("mensal", "anual", "personalizado"):
        if request.GET.get("data_inicio") and request.GET.get("data_fim"):
            modo = "personalizado"
        else:
            modo = "mensal"

    try:
        ano = int(request.GET.get("ano", hoje.year))
        if ano < 2000 or ano > 2100:
            ano = hoje.year
    except ValueError:
        ano = hoje.year

    try:
        mes = int(request.GET.get("mes", hoje.month))
        if mes < 1 or mes > 12:
            mes = hoje.month
    except ValueError:
        mes = hoje.month

    dre_anual = None
    if modo == "anual":
        dre_anual = gerar_dre_anual(ano)
        dre = dre_anual["consolidado"]
        data_inicio, data_fim = dre["data_inicio"], dre["data_fim"]
        titulo_periodo = f"Exercício Anual de {ano}"
    elif modo == "personalizado":
        inicio_padrao, fim_padrao = _intervalo_mes(ano, mes)
        data_inicio, data_fim = inicio_padrao, fim_padrao
        inicio_str = request.GET.get("data_inicio", "").strip()
        fim_str = request.GET.get("data_fim", "").strip()
        if inicio_str and fim_str:
            try:
                di = date.fromisoformat(inicio_str)
                df = date.fromisoformat(fim_str)
                if di > df:
                    messages.warning(
                        request,
                        "A data inicial não pode ser maior que a data final.",
                    )
                else:
                    data_inicio, data_fim = di, df
            except ValueError:
                messages.warning(request, "Datas inválidas. Exibindo o mês atual.")
        dre = gerar_dre(data_inicio, data_fim)
        titulo_periodo = (
            f"Período de {data_inicio.strftime('%d/%m/%Y')} a {data_fim.strftime('%d/%m/%Y')}"
        )
    else:
        dre = gerar_dre_mensal(ano, mes)
        data_inicio, data_fim = dre["data_inicio"], dre["data_fim"]
        titulo_periodo = f"{dre['mes_nome']} de {ano}"

    mes_ant_ano = ano - 1 if mes == 1 else ano
    mes_ant = 12 if mes == 1 else mes - 1
    mes_prox_ano = ano + 1 if mes == 12 else ano
    mes_prox = 1 if mes == 12 else mes + 1

    qtd_lancamentos = LancamentoContabil.objects.filter(
        data_competencia__range=(data_inicio, data_fim)
    ).count()

    return render(
        request,
        "contabil/dre.html",
        {
            "modo": modo,
            "ano": ano,
            "mes": mes,
            "meses_choices": MESES_PT,
            "anos_choices": _anos_disponiveis(ano, hoje.year),
            "mes_ant_ano": mes_ant_ano,
            "mes_ant": mes_ant,
            "mes_prox_ano": mes_prox_ano,
            "mes_prox": mes_prox,
            "ano_anterior": ano - 1,
            "ano_proximo": ano + 1,
            "titulo_periodo": titulo_periodo,
            "dre": dre,
            "dre_anual": dre_anual,
            "data_inicio_iso": data_inicio.isoformat(),
            "data_fim_iso": data_fim.isoformat(),
            "qtd_lancamentos": qtd_lancamentos,
        },
    )


@login_required
def lista_lancamentos(request):
    garantir_plano_contas_padrao()
    origem_filtro = request.GET.get("origem", "").strip()
    qs = (
        LancamentoContabil.objects.select_related(
            "usuario",
            "venda",
            "nota_fiscal_entrada",
            "conta_pagar",
            "conta_receber",
            "estorno",
        )
        .prefetch_related("partidas__conta")
        .order_by("-data_competencia", "-id")
    )
    if origem_filtro in LancamentoContabil.OrigemLancamento.values:
        qs = qs.filter(origem=origem_filtro)

    return render(
        request,
        "contabil/lista_lancamentos.html",
        {
            "lancamentos": list(qs[:150]),
            "origem_filtro": origem_filtro,
            "origem_choices": LancamentoContabil.OrigemLancamento.choices,
        },
    )


@login_required
def novo_lancamento(request):
    garantir_plano_contas_padrao()
    contas = list(
        ContaContabil.objects.filter(ativo=True, aceita_lancamento=True).order_by("codigo")
    )
    hoje = timezone.localdate()

    if request.method == "POST":
        data_str = request.POST.get("data_competencia", "").strip()
        historico = request.POST.get("historico", "").strip()
        documento = request.POST.get("documento_referencia", "").strip()
        conta_debito_id = request.POST.get("conta_debito", "").strip()
        conta_credito_id = request.POST.get("conta_credito", "").strip()
        valor_str = request.POST.get("valor", "").strip().replace(",", ".")

        try:
            try:
                data_comp = date.fromisoformat(data_str) if data_str else hoje
            except ValueError as exc:
                raise ValidationError("Data de competência inválida.") from exc

            try:
                valor = Decimal(valor_str)
            except InvalidOperation as exc:
                raise ValidationError("Informe um valor numérico válido.") from exc

            conta_d = ContaContabil.objects.filter(pk=conta_debito_id, ativo=True).first()
            conta_c = ContaContabil.objects.filter(pk=conta_credito_id, ativo=True).first()
            if conta_d is None or conta_c is None:
                raise ValidationError("Selecione contas válidas de débito e crédito.")
            if conta_d.pk == conta_c.pk:
                raise ValidationError("As contas de débito e crédito devem ser diferentes.")

            lanc = registrar_lancamento(
                data_competencia=data_comp,
                historico=historico,
                documento_referencia=documento,
                origem=LancamentoContabil.OrigemLancamento.MANUAL,
                usuario=request.user,
                partidas=[
                    (conta_d, PartidaContabil.TipoPartida.DEBITO, valor),
                    (conta_c, PartidaContabil.TipoPartida.CREDITO, valor),
                ],
            )
            messages.success(
                request,
                f"Lançamento contábil #{lanc.pk} registrado com sucesso e refletido na DRE.",
            )
            return redirect("contabil:lancamentos")

        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)

    return render(
        request,
        "contabil/novo_lancamento.html",
        {
            "contas": contas,
            "hoje": hoje.isoformat(),
        },
    )


@login_required
@require_POST
def estornar_lancamento_view(request, pk):
    lancamento = get_object_or_404(LancamentoContabil, pk=pk)
    try:
        estorno = estornar_lancamento(lancamento, usuario=request.user)
        messages.success(
            request,
            f"Lançamento #{lancamento.pk} estornado (estorno #{estorno.pk}).",
        )
    except ValidationError as exc:
        for msg in exc.messages:
            messages.error(request, msg)
    return redirect("contabil:lancamentos")


@login_required
def plano_contas(request):
    garantir_plano_contas_padrao()
    contas = ContaContabil.objects.order_by("codigo")
    return render(request, "contabil/plano_contas.html", {"contas": contas})

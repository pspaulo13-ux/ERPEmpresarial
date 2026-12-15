import json
from datetime import datetime, time
from decimal import Decimal, InvalidOperation
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from contabil.services import MESES_PT

from .models import BatidaPonto, FolhaPonto, Funcionario, LocalTrabalho
from .services import (
    autenticar_funcionario_app,
    proxima_batida_sugerida,
    registrar_batida_ponto_app,
)

SESSION_KEY_FUNC_APP = "ponto_app_funcionario_id"


def _ip_cliente(request) -> str | None:
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def _parse_decimal(valor, *, obrigatorio: bool = True) -> Decimal | None:
    texto = str(valor if valor is not None else "").strip().replace(",", ".")
    if not texto:
        if obrigatorio:
            raise ValidationError("Informe um valor numérico válido.")
        return None
    try:
        return Decimal(texto)
    except InvalidOperation as exc:
        raise ValidationError(f"Valor numérico inválido: '{valor}'.") from exc


def funcionario_app_required(view_func):
    """Restringe a view ao funcionário autenticado no App Meu Ponto (isolado do ERP)."""

    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        func_id = request.session.get(SESSION_KEY_FUNC_APP)
        func = (
            Funcionario.objects.filter(pk=func_id, ativo=True)
            .exclude(senha_app="")
            .first()
            if func_id
            else None
        )
        if func is None:
            request.session.pop(SESSION_KEY_FUNC_APP, None)
            if request.content_type == "application/json" or request.headers.get(
                "X-Requested-With"
            ) == "XMLHttpRequest":
                return JsonResponse(
                    {
                        "ok": False,
                        "erro": "Sessão expirada. Faça login novamente no App Meu Ponto.",
                    },
                    status=401,
                )
            return redirect("rh:app_ponto_login")
        request.funcionario_app = func
        return view_func(request, *args, **kwargs)

    return _wrapped


# ==============================================================================
# GESTÃO DE LOCAIS DA EMPRESA (GEOFENCING) — ÁREA DO RH
# ==============================================================================


@login_required
def locais_trabalho_view(request):
    if request.method == "POST":
        acao = request.POST.get("acao", "criar").strip()
        try:
            if acao == "alternar":
                local = get_object_or_404(
                    LocalTrabalho, pk=request.POST.get("local_id")
                )
                local.ativo = not local.ativo
                local.save(update_fields=["ativo", "atualizado_em"])
                status_txt = "ativado" if local.ativo else "desativado"
                messages.success(
                    request, f"Local '{local.nome}' {status_txt} com sucesso."
                )
                return redirect("rh:locais")

            nome = request.POST.get("nome", "").strip()
            endereco = request.POST.get("endereco", "").strip()
            latitude = _parse_decimal(request.POST.get("latitude", ""))
            longitude = _parse_decimal(request.POST.get("longitude", ""))
            try:
                raio = int(request.POST.get("raio_metros", "150") or "150")
            except ValueError as exc:
                raise ValidationError("Raio permitido deve ser um número inteiro em metros.") from exc

            exigir_selfie = request.POST.get("exigir_selfie") == "on"
            ips_wifi = request.POST.get("ips_wifi_autorizados", "").strip()

            if not nome:
                raise ValidationError("Informe o nome do local / unidade da empresa.")

            local = LocalTrabalho(
                nome=nome,
                endereco=endereco,
                latitude=latitude.quantize(Decimal("0.000001")),
                longitude=longitude.quantize(Decimal("0.000001")),
                raio_metros=raio,
                exigir_selfie=exigir_selfie,
                ips_wifi_autorizados=ips_wifi,
                ativo=True,
            )
            local.full_clean()
            local.save()
            messages.success(
                request,
                f"Local '{local.nome}' cadastrado! Funcionários dentro de {local.raio_metros}m já podem bater ponto pelo App.",
            )
            return redirect("rh:locais")
        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)

    locais = list(LocalTrabalho.objects.all())
    app_url = request.build_absolute_uri("/ponto/")
    return render(
        request,
        "rh/locais_trabalho.html",
        {
            "locais": locais,
            "app_url": app_url,
            "ip_atual": _ip_cliente(request) or "",
        },
    )


@login_required
@require_POST
def excluir_local_trabalho_view(request, pk):
    local = get_object_or_404(LocalTrabalho, pk=pk)
    nome = local.nome
    local.delete()
    messages.success(request, f"Local '{nome}' removido.")
    return redirect("rh:locais")


# ==============================================================================
# ARQUIVOS DO PWA (MANIFEST, SERVICE WORKER E ÍCONE SVG)
# ==============================================================================


def app_ponto_manifest(request):
    manifest = {
        "name": "Meu Ponto — ERP Empresarial",
        "short_name": "Meu Ponto",
        "description": "Marcação de ponto por localização, comprovantes e folha de ponto do funcionário.",
        "start_url": reverse("rh:app_ponto_home"),
        "scope": reverse("rh:app_ponto_home"),
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#0f172a",
        "theme_color": "#0f172a",
        "lang": "pt-BR",
        "icons": [
            {
                "src": reverse("rh:app_ponto_icon"),
                "sizes": "any",
                "type": "image/svg+xml",
                "purpose": "any maskable",
            }
        ],
    }
    return HttpResponse(
        json.dumps(manifest, ensure_ascii=False),
        content_type="application/manifest+json; charset=utf-8",
    )


def app_ponto_icon(request):
    svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0f172a"/>
      <stop offset="100%" stop-color="#1d4ed8"/>
    </linearGradient>
  </defs>
  <rect width="512" height="512" rx="112" fill="url(#bg)"/>
  <circle cx="256" cy="240" r="136" fill="none" stroke="#ffffff" stroke-width="26"/>
  <line x1="256" y1="240" x2="256" y2="156" stroke="#ffffff" stroke-width="24" stroke-linecap="round"/>
  <line x1="256" y1="240" x2="322" y2="274" stroke="#4ade80" stroke-width="24" stroke-linecap="round"/>
  <circle cx="256" cy="240" r="16" fill="#4ade80"/>
  <circle cx="378" cy="378" r="56" fill="#16a34a"/>
  <path d="M352 378 l18 18 l36 -38" fill="none" stroke="#ffffff" stroke-width="16" stroke-linecap="round" stroke-linejoin="round"/>
</svg>"""
    return HttpResponse(svg, content_type="image/svg+xml")


def app_ponto_sw(request):
    icon_url = reverse("rh:app_ponto_icon")
    manifest_url = reverse("rh:app_ponto_manifest")
    js = f"""const CACHE_NAME = "meu-ponto-v1";
const STATIC_ASSETS = ["{icon_url}", "{manifest_url}"];

self.addEventListener("install", (event) => {{
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS)).catch(() => {{}})
  );
  self.skipWaiting();
}});

self.addEventListener("activate", (event) => {{
  event.waitUntil(self.clients.claim());
}});

self.addEventListener("fetch", (event) => {{
  if (event.request.method !== "GET") return;
  event.respondWith(
    fetch(event.request).catch(() => caches.match(event.request))
  );
}});
"""
    resp = HttpResponse(js, content_type="application/javascript; charset=utf-8")
    resp["Service-Worker-Allowed"] = reverse("rh:app_ponto_home")
    return resp


# ==============================================================================
# PORTAL / APP MOBILE DO FUNCIONÁRIO (ISOLADO DO ERP)
# ==============================================================================


def app_ponto_login(request):
    if request.session.get(SESSION_KEY_FUNC_APP):
        if (
            Funcionario.objects.filter(
                pk=request.session[SESSION_KEY_FUNC_APP], ativo=True
            )
            .exclude(senha_app="")
            .exists()
        ):
            return redirect("rh:app_ponto_home")

    erro = ""
    cpf_val = ""
    if request.method == "POST":
        cpf_val = request.POST.get("cpf", "").strip()
        senha_val = request.POST.get("senha", "").strip()
        try:
            func = autenticar_funcionario_app(cpf_val, senha_val)
            request.session[SESSION_KEY_FUNC_APP] = func.pk
            request.session.set_expiry(60 * 60 * 24 * 30)  # 30 dias logado no app
            return redirect("rh:app_ponto_home")
        except ValidationError as exc:
            erro = "; ".join(exc.messages)

    return render(
        request,
        "rh/app_ponto/login.html",
        {
            "erro": erro,
            "cpf_val": cpf_val,
        },
    )


@require_POST
def app_ponto_logout(request):
    request.session.pop(SESSION_KEY_FUNC_APP, None)
    return redirect("rh:app_ponto_login")


@funcionario_app_required
def app_ponto_home(request):
    func = request.funcionario_app
    hoje = timezone.localdate()
    inicio_dia = timezone.make_aware(datetime.combine(hoje, time.min))
    fim_dia = timezone.make_aware(datetime.combine(hoje, time.max))

    batidas_hoje = list(
        BatidaPonto.objects.select_related("local_trabalho")
        .filter(funcionario=func, data_hora__range=(inicio_dia, fim_dia))
        .order_by("-data_hora", "-id")
    )
    proxima = proxima_batida_sugerida(func, hoje)
    proxima_label = dict(BatidaPonto.TipoBatida.choices).get(proxima, proxima)

    locais = list(LocalTrabalho.objects.filter(ativo=True))
    locais_json = [
        {
            "id": l.pk,
            "nome": l.nome,
            "endereco": l.endereco,
            "latitude": float(l.latitude),
            "longitude": float(l.longitude),
            "raio_metros": l.raio_metros,
            "exigir_selfie": l.exigir_selfie,
        }
        for l in locais
    ]
    exigir_selfie_algum = any(l.exigir_selfie for l in locais)

    return render(
        request,
        "rh/app_ponto/home.html",
        {
            "funcionario": func,
            "aba_ativa": "ponto",
            "batidas_hoje": batidas_hoje,
            "proxima_tipo": proxima,
            "proxima_label": proxima_label,
            "tipo_choices": BatidaPonto.TipoBatida.choices,
            "locais": locais,
            "locais_json": locais_json,
            "exigir_selfie_algum": exigir_selfie_algum,
            "agora_servidor": timezone.localtime(timezone.now()),
        },
    )


@funcionario_app_required
@require_POST
def app_ponto_bater(request):
    func = request.funcionario_app
    try:
        try:
            dados = json.loads((request.body or b"{}").decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("Dados inválidos enviados pelo aplicativo.") from exc

        if not isinstance(dados, dict):
            raise ValidationError("Payload inválido.")

        lat = _parse_decimal(dados.get("latitude"))
        lon = _parse_decimal(dados.get("longitude"))
        precisao = _parse_decimal(dados.get("precisao_gps"), obrigatorio=False)
        tipo = (dados.get("tipo") or "").strip()
        observacao = (dados.get("observacao") or "").strip()
        foto = (dados.get("foto_registro") or "").strip()
        if len(foto) > 250_000:
            raise ValidationError("Foto enviada excede o tamanho permitido.")

        batida = registrar_batida_ponto_app(
            func,
            latitude=lat,
            longitude=lon,
            precisao_gps=precisao,
            tipo=tipo,
            foto_registro=foto,
            ip_origem=_ip_cliente(request),
            observacao=observacao,
        )
        dt_local = timezone.localtime(batida.data_hora)
        proxima = proxima_batida_sugerida(func, dt_local.date())
        proxima_label = dict(BatidaPonto.TipoBatida.choices).get(proxima, proxima)

        return JsonResponse(
            {
                "ok": True,
                "proxima_label": proxima_label,
                "comprovante_url": reverse(
                    "rh:app_ponto_comprovante_detalhe", args=[batida.pk]
                ),
                "comprovante": {
                    "id": batida.pk,
                    "nsr": batida.nsr_formatado,
                    "tipo": batida.tipo,
                    "tipo_label": batida.get_tipo_display(),
                    "data_hora": dt_local.strftime("%d/%m/%Y %H:%M:%S"),
                    "hora": dt_local.strftime("%H:%M:%S"),
                    "codigo_autenticacao": batida.codigo_autenticacao,
                    "local": batida.local_trabalho.nome if batida.local_trabalho else "",
                    "distancia": (
                        f"{batida.distancia_empresa_metros:.0f}"
                        if batida.distancia_empresa_metros is not None
                        else ""
                    ),
                },
            }
        )
    except ValidationError as exc:
        return JsonResponse({"ok": False, "erro": "; ".join(exc.messages)}, status=400)


@funcionario_app_required
def app_ponto_comprovantes(request):
    func = request.funcionario_app
    hoje = timezone.localdate()

    try:
        ano = int(request.GET.get("ano", hoje.year))
    except ValueError:
        ano = hoje.year
    try:
        mes = int(request.GET.get("mes", hoje.month))
        if not (1 <= mes <= 12):
            mes = hoje.month
    except ValueError:
        mes = hoje.month

    batidas = list(
        BatidaPonto.objects.select_related("local_trabalho")
        .filter(
            funcionario=func,
            data_hora__year=ano,
            data_hora__month=mes,
        )
        .order_by("-data_hora", "-id")
    )

    anos_disponiveis = sorted(
        {hoje.year, ano}
        | {
            d.year
            for d in BatidaPonto.objects.filter(funcionario=func).dates(
                "data_hora", "year"
            )
        },
        reverse=True,
    )

    return render(
        request,
        "rh/app_ponto/comprovantes.html",
        {
            "funcionario": func,
            "aba_ativa": "comprovantes",
            "batidas": batidas,
            "ano_sel": ano,
            "mes_sel": mes,
            "meses_choices": MESES_PT,
            "anos_disponiveis": anos_disponiveis,
        },
    )


@funcionario_app_required
def app_ponto_comprovante_detalhe(request, pk):
    func = request.funcionario_app
    batida = get_object_or_404(
        BatidaPonto.objects.select_related(
            "funcionario",
            "local_trabalho",
            "registro_ponto__folha_ponto",
        ),
        pk=pk,
        funcionario=func,
    )
    return render(
        request,
        "rh/app_ponto/comprovante_detalhe.html",
        {
            "funcionario": func,
            "aba_ativa": "comprovantes",
            "batida": batida,
        },
    )


@funcionario_app_required
def app_ponto_folha(request):
    func = request.funcionario_app
    hoje = timezone.localdate()

    try:
        ano = int(request.GET.get("ano", hoje.year))
    except ValueError:
        ano = hoje.year
    try:
        mes = int(request.GET.get("mes", hoje.month))
        if not (1 <= mes <= 12):
            mes = hoje.month
    except ValueError:
        mes = hoje.month

    folha = (
        FolhaPonto.objects.filter(
            funcionario=func,
            competencia_ano=ano,
            competencia_mes=mes,
        )
        .prefetch_related("registros")
        .first()
    )
    registros = list(folha.registros.order_by("data")) if folha else []
    folhas_disponiveis = list(
        FolhaPonto.objects.filter(funcionario=func).order_by(
            "-competencia_ano", "-competencia_mes"
        )[:24]
    )

    return render(
        request,
        "rh/app_ponto/folha.html",
        {
            "funcionario": func,
            "aba_ativa": "folha",
            "folha": folha,
            "registros": registros,
            "folhas_disponiveis": folhas_disponiveis,
            "ano_sel": ano,
            "mes_sel": mes,
            "meses_choices": MESES_PT,
        },
    )

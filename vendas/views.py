import hashlib
import json
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from cadastros.models import Cliente
from produtos.models import Produto

from .models import CaixaPDV, MovimentoCaixaPDV, Venda
from .permissions import usuario_eh_somente_caixa, usuario_pode_cancelar_venda
from .services import (
    abrir_caixa_pdv,
    calcular_resumo_caixa,
    cancelar_venda,
    fechar_caixa_pdv,
    finalizar_venda,
    obter_caixa_aberto,
    registrar_movimento_caixa,
    registrar_venda_pdv,
)


def _parse_decimal(valor, padrao: Decimal | None = None) -> Decimal:
    texto = str(valor if valor is not None else "").strip().replace(",", ".")
    if not texto:
        if padrao is not None:
            return padrao
        raise ValidationError("Valor numérico obrigatório.")
    try:
        return Decimal(texto)
    except InvalidOperation as exc:
        raise ValidationError(f"Valor numérico inválido: '{valor}'.") from exc


def _montar_catalogo_pdv(user) -> dict:
    produtos = list(Produto.objects.filter(ativo=True).order_by("nome"))
    clientes = list(Cliente.objects.filter(ativo=True).order_by("nome"))
    caixa_aberto = obter_caixa_aberto()

    produtos_data = [
        {
            "id": p.pk,
            "sku": p.sku,
            "nome": p.nome,
            "codigo_barras": p.codigo_barras,
            "unidade": p.unidade,
            "preco_venda": str(p.preco_venda),
            "estoque_atual": str(p.estoque_atual),
            "estoque_baixo": p.estoque_baixo,
            "atualizado_em": p.atualizado_em.isoformat() if p.atualizado_em else "",
        }
        for p in produtos
    ]
    clientes_data = [{"id": c.pk, "nome": c.nome} for c in clientes]
    caixa_data = (
        {
            "id": caixa_aberto.pk,
            "valor_abertura": str(caixa_aberto.valor_abertura),
            "operador": (
                caixa_aberto.operador.get_username()
                if caixa_aberto.operador_id
                else ""
            ),
            "aberto_em": timezone.localtime(caixa_aberto.aberto_em).strftime(
                "%d/%m/%Y %H:%M"
            ),
        }
        if caixa_aberto is not None
        else None
    )

    assinatura_raw = json.dumps(
        {"p": produtos_data, "c": clientes_data, "cx": caixa_data},
        sort_keys=True,
        ensure_ascii=False,
    )
    versao = hashlib.sha256(assinatura_raw.encode("utf-8")).hexdigest()[:16]
    agora_local = timezone.localtime(timezone.now())

    return {
        "ok": True,
        "produtos": produtos_data,
        "clientes": clientes_data,
        "caixa_aberto": caixa_data,
        "versao_catalogo": versao,
        "atualizado_em": agora_local.isoformat(),
        "atualizado_hora": agora_local.strftime("%H:%M:%S"),
        "usuario": {
            "username": user.get_username(),
            "somente_caixa": usuario_eh_somente_caixa(user),
            "pode_cancelar_venda": usuario_pode_cancelar_venda(user),
        },
    }


def _parse_data_offline(valor) -> timezone.datetime | None:
    if not valor:
        return None
    dt = parse_datetime(str(valor).strip())
    if dt is None:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


@login_required
def lista_vendas(request):
    status_filtro = request.GET.get("status", "").strip()
    vendas_qs = (
        Venda.objects.select_related("cliente", "usuario")
        .prefetch_related("itens__produto")
        .order_by("-criado_em", "-id")
    )
    if status_filtro in Venda.StatusVenda.values:
        vendas_qs = vendas_qs.filter(status=status_filtro)

    vendas = list(vendas_qs[:100])
    finalizadas = [v for v in vendas if v.status == Venda.StatusVenda.FINALIZADA]
    faturamento_total = sum(
        (v.valor_total for v in finalizadas),
        Decimal("0.00"),
    )

    return render(
        request,
        "vendas/lista_vendas.html",
        {
            "vendas": vendas,
            "status_filtro": status_filtro,
            "status_choices": Venda.StatusVenda.choices,
            "qtd_finalizadas": len(finalizadas),
            "faturamento_total": faturamento_total,
        },
    )


@login_required
def nova_venda(request):
    clientes = Cliente.objects.filter(ativo=True).order_by("nome")
    produtos = list(Produto.objects.filter(ativo=True).order_by("nome"))
    catalogo_payload = _montar_catalogo_pdv(request.user)

    if request.method == "POST":
        cliente_id = request.POST.get("cliente", "").strip()
        forma_pagamento = request.POST.get(
            "forma_pagamento", Venda.FormaPagamento.PIX
        ).strip()
        observacao = request.POST.get("observacao", "").strip()
        acao = request.POST.get("acao", "finalizar").strip()
        codigo_offline = request.POST.get("codigo_offline", "").strip() or None

        produto_ids = request.POST.getlist("produto_id")
        quantidades = request.POST.getlist("quantidade")
        precos = request.POST.getlist("preco_unitario")

        try:
            desconto = _parse_decimal(
                request.POST.get("desconto", "0"),
                padrao=Decimal("0.00"),
            )
            if desconto < 0:
                raise ValidationError("O desconto não pode ser negativo.")

            if forma_pagamento not in Venda.FormaPagamento.values:
                raise ValidationError("Forma de pagamento inválida.")

            cliente = None
            if cliente_id:
                cliente = Cliente.objects.filter(pk=cliente_id, ativo=True).first()
                if cliente is None:
                    raise ValidationError("Cliente selecionado não encontrado.")

            itens_payload = []
            for prod_id, qtd_str, preco_str in zip(produto_ids, quantidades, precos):
                prod_id = prod_id.strip()
                if not prod_id:
                    continue
                produto = Produto.objects.filter(pk=prod_id).first()
                if produto is None:
                    raise ValidationError(f"Produto #{prod_id} não encontrado.")
                quantidade = _parse_decimal(qtd_str)
                if quantidade <= 0:
                    raise ValidationError(
                        f"Quantidade inválida para o produto {produto.nome}."
                    )
                preco_unitario = _parse_decimal(
                    preco_str,
                    padrao=produto.preco_venda,
                )
                if preco_unitario < 0:
                    raise ValidationError(
                        f"Preço unitário inválido para o produto {produto.nome}."
                    )
                itens_payload.append((produto, quantidade, preco_unitario))

            venda, _ = registrar_venda_pdv(
                itens_payload=itens_payload,
                cliente=cliente,
                forma_pagamento=forma_pagamento,
                desconto=desconto,
                observacao=observacao,
                acao=acao,
                usuario=request.user,
                codigo_offline=codigo_offline,
            )

            if acao == "finalizar":
                messages.success(
                    request,
                    f"Venda #{venda.pk} finalizada com sucesso! Estoque baixado automaticamente.",
                )
            else:
                messages.info(
                    request,
                    f"Venda #{venda.pk} salva em aberto (aguardando finalização).",
                )
            return redirect("vendas:detalhe", pk=venda.pk)

        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)

    return render(
        request,
        "vendas/nova_venda.html",
        {
            "clientes": clientes,
            "produtos": produtos,
            "produtos_json": catalogo_payload["produtos"],
            "catalogo_inicial_json": catalogo_payload,
            "formas_pagamento": Venda.FormaPagamento.choices,
            "caixa_aberto": obter_caixa_aberto(),
        },
    )


@never_cache
@require_GET
def pdv_ping_api(request):
    """Health-check leve para o PDV distinguir queda de internet vs. sessão expirada."""
    if not request.user.is_authenticated:
        return JsonResponse(
            {
                "ok": False,
                "autenticado": False,
                "erro": "Sessão expirada. Faça login novamente para sincronizar.",
            },
            status=401,
        )
    agora_local = timezone.localtime(timezone.now())
    return JsonResponse(
        {
            "ok": True,
            "autenticado": True,
            "usuario": request.user.get_username(),
            "servidor_em": agora_local.isoformat(),
            "servidor_hora": agora_local.strftime("%H:%M:%S"),
        }
    )


@never_cache
@require_GET
def pdv_catalogo_api(request):
    """Retorna snapshot atualizado de produtos, preços, estoques, clientes e caixa aberto."""
    if not request.user.is_authenticated:
        return JsonResponse(
            {
                "ok": False,
                "autenticado": False,
                "erro": "Sessão expirada. Faça login novamente.",
            },
            status=401,
        )
    return JsonResponse(_montar_catalogo_pdv(request.user))


@never_cache
@require_POST
def pdv_sincronizar_api(request):
    """
    Recebe uma ou mais vendas do PDV (online em tempo real ou fila offline) e
    processa cada venda de forma independente e idempotente por `codigo_offline`.
    """
    if not request.user.is_authenticated:
        return JsonResponse(
            {
                "ok": False,
                "autenticado": False,
                "erro": "Sessão expirada. Faça login novamente para sincronizar.",
            },
            status=401,
        )

    try:
        payload = json.loads((request.body or b"{}").decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse(
            {"ok": False, "erro": "JSON inválido enviado pelo PDV."},
            status=400,
        )

    if isinstance(payload, dict) and isinstance(payload.get("vendas"), list):
        vendas_lista = payload["vendas"]
    elif isinstance(payload, dict):
        vendas_lista = [payload]
    else:
        return JsonResponse(
            {"ok": False, "erro": "Formato de payload inválido."},
            status=400,
        )

    if not vendas_lista:
        return JsonResponse(
            {
                "ok": True,
                "resultados": [],
                "sincronizadas": 0,
                "erros": 0,
                "servidor_em": timezone.localtime(timezone.now()).isoformat(),
            }
        )

    resultados = []
    qtd_ok = 0
    qtd_erro = 0

    for item_venda_req in vendas_lista:
        if not isinstance(item_venda_req, dict):
            qtd_erro += 1
            resultados.append(
                {
                    "codigo_offline": "",
                    "ok": False,
                    "erro": "Registro de venda inválido.",
                    "tipo_erro": "validacao",
                }
            )
            continue

        codigo_offline = str(item_venda_req.get("codigo_offline") or "").strip() or None
        try:
            forma_pagamento = str(
                item_venda_req.get("forma_pagamento") or Venda.FormaPagamento.PIX
            ).strip()
            acao = str(item_venda_req.get("acao") or "finalizar").strip()
            observacao = str(item_venda_req.get("observacao") or "").strip()
            desconto = _parse_decimal(
                item_venda_req.get("desconto", "0"),
                padrao=Decimal("0.00"),
            )
            criado_offline_em = _parse_data_offline(
                item_venda_req.get("criado_offline_em")
            )

            cliente = None
            cliente_id = item_venda_req.get("cliente_id")
            if cliente_id not in (None, ""):
                try:
                    cliente = Cliente.objects.filter(pk=int(cliente_id)).first()
                except (TypeError, ValueError) as exc:
                    raise ValidationError("Cliente selecionado inválido.") from exc
                if cliente is None:
                    raise ValidationError(
                        f"Cliente #{cliente_id} não encontrado no servidor."
                    )

            itens_raw = item_venda_req.get("itens")
            if not isinstance(itens_raw, list) or not itens_raw:
                raise ValidationError(
                    "Adicione ao menos um produto ao carrinho da venda."
                )

            itens_payload = []
            for linha in itens_raw:
                if not isinstance(linha, dict):
                    raise ValidationError("Item de venda em formato inválido.")
                prod_id = linha.get("produto_id")
                try:
                    produto = Produto.objects.filter(pk=int(prod_id)).first()
                except (TypeError, ValueError) as exc:
                    raise ValidationError("Produto informado inválido.") from exc
                if produto is None:
                    raise ValidationError(f"Produto #{prod_id} não encontrado.")
                quantidade = _parse_decimal(linha.get("quantidade"))
                if quantidade <= 0:
                    raise ValidationError(
                        f"Quantidade inválida para o produto {produto.nome}."
                    )
                preco_unitario = _parse_decimal(
                    linha.get("preco_unitario"),
                    padrao=produto.preco_venda,
                )
                if preco_unitario < 0:
                    raise ValidationError(
                        f"Preço unitário inválido para o produto {produto.nome}."
                    )
                itens_payload.append((produto, quantidade, preco_unitario))

            venda, duplicada = registrar_venda_pdv(
                itens_payload=itens_payload,
                cliente=cliente,
                forma_pagamento=forma_pagamento,
                desconto=desconto,
                observacao=observacao,
                acao=acao,
                usuario=request.user,
                codigo_offline=codigo_offline,
                criado_offline_em=criado_offline_em,
            )

            qtd_ok += 1
            resultados.append(
                {
                    "codigo_offline": codigo_offline or "",
                    "ok": True,
                    "duplicada": duplicada,
                    "venda_id": venda.pk,
                    "status": venda.status,
                    "status_label": venda.get_status_display(),
                    "valor_total": str(venda.valor_total),
                    "forma_pagamento": venda.forma_pagamento,
                    "forma_pagamento_label": venda.get_forma_pagamento_display(),
                    "detalhe_url": reverse("vendas:detalhe", args=[venda.pk]),
                }
            )
        except ValidationError as exc:
            qtd_erro += 1
            mensagem_erro = "; ".join(exc.messages)
            tipo_erro = (
                "estoque" if "estoque" in mensagem_erro.lower() else "validacao"
            )
            resultados.append(
                {
                    "codigo_offline": codigo_offline or "",
                    "ok": False,
                    "erro": mensagem_erro,
                    "tipo_erro": tipo_erro,
                }
            )

    catalogo_atual = _montar_catalogo_pdv(request.user)
    return JsonResponse(
        {
            "ok": True,
            "resultados": resultados,
            "sincronizadas": qtd_ok,
            "erros": qtd_erro,
            "catalogo": catalogo_atual,
            "servidor_em": catalogo_atual["atualizado_em"],
        }
    )


# ==============================================================================
# ARQUIVOS PWA DO PDV OFFLINE / HÍBRIDO (MANIFEST, ÍCONE E SERVICE WORKER)
# ==============================================================================


@require_GET
def pdv_manifest(request):
    manifest = {
        "name": "PDV — ERP Empresarial",
        "short_name": "PDV ERP",
        "description": "Ponto de Venda híbrido online e offline com sincronização automática.",
        "start_url": reverse("vendas:nova"),
        "scope": reverse("vendas:lista"),
        "display": "standalone",
        "background_color": "#0f172a",
        "theme_color": "#0f172a",
        "lang": "pt-BR",
        "icons": [
            {
                "src": reverse("vendas:pdv_icon"),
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


@require_GET
def pdv_icon(request):
    svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
  <defs>
    <linearGradient id="pdvbg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0f172a"/>
      <stop offset="100%" stop-color="#1d4ed8"/>
    </linearGradient>
  </defs>
  <rect width="512" height="512" rx="112" fill="url(#pdvbg)"/>
  <rect x="96" y="128" width="320" height="196" rx="24" fill="#ffffff" fill-opacity="0.14" stroke="#ffffff" stroke-width="20"/>
  <rect x="136" y="168" width="240" height="52" rx="10" fill="#4ade80"/>
  <rect x="136" y="246" width="54" height="44" rx="8" fill="#ffffff"/>
  <rect x="208" y="246" width="54" height="44" rx="8" fill="#ffffff"/>
  <rect x="280" y="246" width="96" height="44" rx="8" fill="#93c5fd"/>
  <path d="M126 364 h260 a20 20 0 0 1 20 20 v16 a12 12 0 0 1 -12 12 h-276 a12 12 0 0 1 -12 -12 v-16 a20 20 0 0 1 20 -20 z" fill="#ffffff"/>
</svg>"""
    return HttpResponse(svg, content_type="image/svg+xml")


@never_cache
@require_GET
def pdv_sw(request):
    pdv_url = reverse("vendas:nova")
    manifest_url = reverse("vendas:pdv_manifest")
    icon_url = reverse("vendas:pdv_icon")
    scope_url = reverse("vendas:lista")

    js = f"""const CACHE_NAME = "erp-pdv-hibrido-v1";
const PDV_URL = "{pdv_url}";
const STATIC_ASSETS = ["{manifest_url}", "{icon_url}"];

self.addEventListener("install", (event) => {{
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS)).catch(() => {{}})
  );
  self.skipWaiting();
}});

self.addEventListener("activate", (event) => {{
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
}});

self.addEventListener("fetch", (event) => {{
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // APIs dinâmicas do PDV nunca devem ser servidas do cache do SW
  if (url.pathname.startsWith("/vendas/pdv/ping") || url.pathname.startsWith("/vendas/pdv/catalogo") || url.pathname.startsWith("/vendas/pdv/sincronizar")) {{
    return;
  }}

  // Página principal do PDV: Network-First com fallback para cache offline
  if (url.pathname === PDV_URL || url.pathname === PDV_URL.replace(/\\/$/, "")) {{
    event.respondWith(
      fetch(req)
        .then((resp) => {{
          if (resp && resp.status === 200 && !resp.redirected && resp.url.includes(PDV_URL)) {{
            const clone = resp.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(PDV_URL, clone)).catch(() => {{}});
          }}
          return resp;
        }})
        .catch(() => caches.match(PDV_URL))
    );
    return;
  }}

  // Assets estáticos do PWA (manifest/ícone)
  if (STATIC_ASSETS.includes(url.pathname)) {{
    event.respondWith(
      caches.match(req).then((cached) => cached || fetch(req).then((resp) => {{
        if (resp && resp.status === 200) {{
          const clone = resp.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(req, clone)).catch(() => {{}});
        }}
        return resp;
      }}))
    );
  }}
}});
"""
    resp = HttpResponse(js, content_type="application/javascript; charset=utf-8")
    resp["Service-Worker-Allowed"] = scope_url
    return resp


@login_required
def detalhe_venda(request, pk):
    venda = get_object_or_404(
        Venda.objects.select_related("cliente", "usuario").prefetch_related(
            "itens__produto",
            "itens__movimentacao_estoque",
        ),
        pk=pk,
    )
    return render(request, "vendas/detalhe_venda.html", {"venda": venda})


@login_required
@require_POST
def finalizar_venda_view(request, pk):
    venda = get_object_or_404(Venda, pk=pk)
    try:
        finalizar_venda(venda, usuario=request.user)
        messages.success(
            request,
            f"Venda #{venda.pk} finalizada e baixada do estoque com sucesso.",
        )
    except ValidationError as exc:
        for msg in exc.messages:
            messages.error(request, msg)
    return redirect("vendas:detalhe", pk=venda.pk)


@login_required
@require_POST
def cancelar_venda_view(request, pk):
    venda = get_object_or_404(Venda, pk=pk)
    if not usuario_pode_cancelar_venda(request.user):
        messages.error(
            request,
            "Cancelamento de vendas é restrito ao administrador ou gerente.",
        )
        return redirect("vendas:detalhe", pk=venda.pk)

    estava_finalizada = venda.status == Venda.StatusVenda.FINALIZADA
    try:
        cancelar_venda(venda, usuario=request.user)
        if estava_finalizada:
            messages.success(
                request,
                f"Venda #{venda.pk} cancelada e itens estornados ao estoque automaticamente.",
            )
        else:
            messages.success(request, f"Venda #{venda.pk} cancelada.")
    except ValidationError as exc:
        for msg in exc.messages:
            messages.error(request, msg)
    return redirect("vendas:detalhe", pk=venda.pk)


@login_required
def caixa_pdv_view(request):
    caixa_aberto = obter_caixa_aberto()

    if request.method == "POST":
        acao = request.POST.get("acao", "").strip()
        try:
            if acao == "abrir":
                valor_abertura = _parse_decimal(
                    request.POST.get("valor_abertura", "0"),
                    padrao=Decimal("0.00"),
                )
                obs = request.POST.get("observacao_abertura", "").strip()
                caixa = abrir_caixa_pdv(
                    valor_abertura=valor_abertura,
                    observacao=obs,
                    operador=request.user,
                )
                messages.success(
                    request,
                    f"Caixa #{caixa.pk} aberto com fundo de troco de R$ {caixa.valor_abertura:.2f}.",
                )
                return redirect("vendas:caixa")

            if acao == "movimento":
                if caixa_aberto is None:
                    raise ValidationError("Não há caixa aberto para registrar sangria/suprimento.")
                tipo = request.POST.get("tipo", MovimentoCaixaPDV.TipoMovimento.SANGRIA).strip()
                valor = _parse_decimal(request.POST.get("valor", ""))
                motivo = request.POST.get("motivo", "").strip()
                mov = registrar_movimento_caixa(
                    caixa_aberto,
                    tipo=tipo,
                    valor=valor,
                    motivo=motivo,
                    usuario=request.user,
                )
                messages.success(
                    request,
                    f"{mov.get_tipo_display()} de R$ {mov.valor:.2f} registrada no Caixa #{caixa_aberto.pk}.",
                )
                return redirect("vendas:caixa")

            if acao == "fechar":
                if caixa_aberto is None:
                    raise ValidationError("Não há caixa aberto para fechar.")
                conf_din = _parse_decimal(
                    request.POST.get("conferido_dinheiro", "0"),
                    padrao=Decimal("0.00"),
                )
                conf_pix = _parse_decimal(
                    request.POST.get("conferido_pix", "0"),
                    padrao=Decimal("0.00"),
                )
                conf_deb = _parse_decimal(
                    request.POST.get("conferido_debito", "0"),
                    padrao=Decimal("0.00"),
                )
                conf_cre = _parse_decimal(
                    request.POST.get("conferido_credito", "0"),
                    padrao=Decimal("0.00"),
                )
                obs_fech = request.POST.get("observacao_fechamento", "").strip()
                caixa_fechado = fechar_caixa_pdv(
                    caixa_aberto,
                    conferido_dinheiro=conf_din,
                    conferido_pix=conf_pix,
                    conferido_debito=conf_deb,
                    conferido_credito=conf_cre,
                    observacao=obs_fech,
                    usuario=request.user,
                )
                if caixa_fechado.diferenca_total == Decimal("0.00"):
                    messages.success(
                        request,
                        f"Caixa #{caixa_fechado.pk} fechado com sucesso! Conferência 100% batida (diferença R$ 0,00).",
                    )
                else:
                    messages.warning(
                        request,
                        f"Caixa #{caixa_fechado.pk} fechado com diferença de R$ {caixa_fechado.diferenca_total:+.2f}.",
                    )
                return redirect("vendas:detalhe_caixa", pk=caixa_fechado.pk)

        except ValidationError as exc:
            for msg in exc.messages:
                messages.error(request, msg)

    resumo = calcular_resumo_caixa(caixa_aberto) if caixa_aberto is not None else None
    historico_caixas = list(
        CaixaPDV.objects.select_related("operador", "fechado_por")
        .filter(status=CaixaPDV.StatusCaixa.FECHADO)
        .order_by("-fechado_em", "-id")[:30]
    )

    return render(
        request,
        "vendas/caixa_pdv.html",
        {
            "caixa_aberto": caixa_aberto,
            "resumo": resumo,
            "historico_caixas": historico_caixas,
        },
    )


@login_required
def detalhe_caixa_pdv_view(request, pk):
    caixa = get_object_or_404(
        CaixaPDV.objects.select_related("operador", "fechado_por"),
        pk=pk,
    )
    resumo = calcular_resumo_caixa(caixa)
    return render(
        request,
        "vendas/detalhe_caixa_pdv.html",
        {
            "caixa": caixa,
            "resumo": resumo,
        },
    )

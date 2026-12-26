from django.conf import settings
from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import Resolver404, resolve

from .permissions import usuario_eh_somente_caixa

ROTAS_PERMITIDAS_CAIXA_PDV = frozenset(
    {
        "login",
        "logout",
        "vendas:nova",
        "vendas:caixa",
        "vendas:detalhe_caixa",
        "vendas:detalhe",
        "vendas:finalizar",
        "vendas:pdv_ping",
        "vendas:pdv_catalogo",
        "vendas:pdv_sincronizar",
        "vendas:pdv_manifest",
        "vendas:pdv_icon",
        "vendas:pdv_sw",
    }
)


def _requisicao_json(request) -> bool:
    accept = request.headers.get("Accept", "")
    return (
        request.content_type == "application/json"
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in accept
    )


class RestricaoCaixaPDVMiddleware:
    """
    Restringe usuários do grupo `Caixa PDV` (não-staff e não-superusuários)
    exclusivamente ao PDV e ao controle de caixa (abertura, sangria, suprimento
    e fechamento), bloqueando cancelamento de vendas e demais módulos do ERP.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if usuario_eh_somente_caixa(user):
            path = request.path_info or "/"
            static_url = settings.STATIC_URL or "/static/"
            if path == "/" or path.startswith(static_url):
                return self.get_response(request)

            try:
                match = resolve(path)
                view_name = match.view_name
            except Resolver404:
                view_name = ""

            if view_name not in ROTAS_PERMITIDAS_CAIXA_PDV:
                if view_name == "vendas:cancelar":
                    mensagem = (
                        "Cancelamento de vendas é restrito ao administrador ou gerente."
                    )
                else:
                    mensagem = (
                        "Acesso restrito: seu perfil Caixa PDV permite acessar "
                        "apenas o PDV e o controle de caixa."
                    )

                if _requisicao_json(request):
                    return JsonResponse({"ok": False, "erro": mensagem}, status=403)

                messages.warning(request, mensagem)
                return redirect("vendas:nova")

        return self.get_response(request)

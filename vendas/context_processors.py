from .permissions import usuario_eh_somente_caixa, usuario_pode_cancelar_venda


def permissoes_pdv(request):
    user = getattr(request, "user", None)
    return {
        "usuario_somente_caixa": usuario_eh_somente_caixa(user),
        "pode_cancelar_venda": usuario_pode_cancelar_venda(user),
    }

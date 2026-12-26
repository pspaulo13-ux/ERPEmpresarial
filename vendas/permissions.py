GRUPO_CAIXA_PDV = "Caixa PDV"


def usuario_eh_somente_caixa(user) -> bool:
    """
    Retorna True quando o usuário tem perfil restrito ao PDV e controle de caixa.

    Superusuários e membros da equipe (is_staff) sempre mantêm acesso gerencial
    completo ao ERP, mesmo que também façam parte do grupo Caixa PDV.
    """
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or user.is_staff:
        return False
    return user.groups.filter(name=GRUPO_CAIXA_PDV).exists()


def usuario_pode_cancelar_venda(user) -> bool:
    """
    Cancelamento de vendas (com estorno de estoque/financeiro/contábil) é
    restrito a administradores e gerentes (is_superuser, is_staff ou permissão
    explícita, nunca para o perfil somente Caixa PDV).
    """
    if not user or not user.is_authenticated:
        return False
    if usuario_eh_somente_caixa(user):
        return False
    return bool(
        user.is_superuser
        or user.is_staff
        or user.has_perm("vendas.delete_venda")
    )

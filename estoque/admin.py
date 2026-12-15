from django.contrib import admin, messages
from django.core.exceptions import ValidationError

from .models import MovimentacaoEstoque
from .services import estornar_movimentacao


@admin.register(MovimentacaoEstoque)
class MovimentacaoEstoqueAdmin(admin.ModelAdmin):
    list_display = (
        "criado_em",
        "produto",
        "tipo",
        "motivo",
        "quantidade",
        "mostrar_variacao",
        "saldo_anterior",
        "saldo_posterior",
        "documento_referencia",
        "mostrar_estornada",
        "usuario",
    )
    list_select_related = ("produto", "usuario", "estorno")
    list_filter = ("tipo", "motivo", "criado_em")
    search_fields = (
        "produto__nome",
        "produto__sku",
        "documento_referencia",
        "observacao",
    )
    autocomplete_fields = ("produto",)
    date_hierarchy = "criado_em"
    readonly_fields = (
        "saldo_anterior",
        "saldo_posterior",
        "movimentacao_origem",
        "usuario",
        "criado_em",
    )
    actions = ("acao_estornar_movimentacoes",)
    fieldsets = (
        (
            "Movimentação",
            {
                "fields": (
                    "produto",
                    "tipo",
                    "motivo",
                    "quantidade",
                    "custo_unitario",
                )
            },
        ),
        (
            "Referência e Observações",
            {
                "fields": ("documento_referencia", "observacao"),
            },
        ),
        (
            "Auditoria",
            {
                "fields": (
                    "saldo_anterior",
                    "saldo_posterior",
                    "movimentacao_origem",
                    "usuario",
                    "criado_em",
                ),
            },
        ),
    )

    @admin.display(description="Variação")
    def mostrar_variacao(self, obj):
        variacao = obj.variacao
        if variacao > 0:
            return f"+{variacao}"
        return str(variacao)

    @admin.display(boolean=True, description="Estornada")
    def mostrar_estornada(self, obj):
        return obj.foi_estornada

    def save_model(self, request, obj, form, change):
        if not change:
            obj.usuario = request.user
        super().save_model(request, obj, form, change)

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="Estornar movimentações selecionadas")
    def acao_estornar_movimentacoes(self, request, queryset):
        estornadas = 0
        for movimentacao in queryset.order_by("id"):
            try:
                estornar_movimentacao(movimentacao, usuario=request.user)
                estornadas += 1
            except ValidationError as exc:
                mensagens = "; ".join(exc.messages)
                self.message_user(
                    request,
                    f"Movimentação #{movimentacao.pk}: {mensagens}",
                    level=messages.ERROR,
                )

        if estornadas:
            self.message_user(
                request,
                f"{estornadas} movimentação(ões) estornada(s) com sucesso.",
                level=messages.SUCCESS,
            )

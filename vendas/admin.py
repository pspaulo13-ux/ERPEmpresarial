from django.contrib import admin, messages
from django.core.exceptions import ValidationError

from .models import CaixaPDV, ItemVenda, MovimentoCaixaPDV, Venda
from .services import cancelar_venda, finalizar_venda


class MovimentoCaixaPDVInline(admin.TabularInline):
    model = MovimentoCaixaPDV
    extra = 0
    readonly_fields = ("tipo", "valor", "motivo", "usuario", "criado_em")

    def has_add_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CaixaPDV)
class CaixaPDVAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "status",
        "operador",
        "aberto_em",
        "fechado_em",
        "valor_abertura",
        "esperado_dinheiro",
        "esperado_pix",
        "esperado_debito",
        "esperado_credito",
        "total_sangrias",
        "diferenca_total",
    )
    list_filter = ("status", "aberto_em")
    readonly_fields = (
        "status",
        "aberto_em",
        "fechado_em",
        "fechado_por",
        "esperado_dinheiro",
        "esperado_pix",
        "esperado_debito",
        "esperado_credito",
        "total_sangrias",
        "total_suprimentos",
        "diferenca_total",
    )
    inlines = (MovimentoCaixaPDVInline,)


class ItemVendaInline(admin.TabularInline):
    model = ItemVenda
    extra = 1
    autocomplete_fields = ("produto",)
    fields = (
        "produto",
        "quantidade",
        "preco_unitario",
        "mostrar_subtotal",
        "movimentacao_estoque",
    )
    readonly_fields = ("mostrar_subtotal", "movimentacao_estoque")

    @admin.display(description="Subtotal")
    def mostrar_subtotal(self, obj):
        if obj.pk is None:
            return "-"
        return f"R$ {obj.subtotal:.2f}"

    def _editavel(self, obj):
        return obj is None or obj.status == Venda.StatusVenda.ABERTA

    def has_add_permission(self, request, obj=None):
        return self._editavel(obj)

    def has_change_permission(self, request, obj=None):
        return self._editavel(obj)

    def has_delete_permission(self, request, obj=None):
        return self._editavel(obj)


@admin.register(Venda)
class VendaAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "mostrar_cliente",
        "forma_pagamento",
        "status",
        "desconto",
        "mostrar_total",
        "criado_em",
        "finalizada_em",
        "usuario",
    )
    list_select_related = ("cliente", "usuario")
    list_filter = ("status", "forma_pagamento", "criado_em")
    search_fields = ("id", "cliente__nome", "observacao", "codigo_offline")
    autocomplete_fields = ("cliente",)
    date_hierarchy = "criado_em"
    readonly_fields = (
        "status",
        "codigo_offline",
        "criado_offline_em",
        "finalizada_em",
        "usuario",
        "criado_em",
        "atualizado_em",
    )
    inlines = (ItemVendaInline,)
    actions = ("acao_finalizar_vendas", "acao_cancelar_vendas")
    fieldsets = (
        (
            "Dados da Venda",
            {
                "fields": (
                    "cliente",
                    "forma_pagamento",
                    "desconto",
                    "observacao",
                )
            },
        ),
        (
            "Controle",
            {
                "fields": (
                    "status",
                    "codigo_offline",
                    "criado_offline_em",
                    "finalizada_em",
                    "usuario",
                    "criado_em",
                    "atualizado_em",
                )
            },
        ),
    )

    @admin.display(description="Cliente")
    def mostrar_cliente(self, obj):
        return obj.cliente.nome if obj.cliente_id else "Consumidor final"

    @admin.display(description="Valor total")
    def mostrar_total(self, obj):
        return f"R$ {obj.valor_total:.2f}"

    def save_model(self, request, obj, form, change):
        if not change:
            obj.usuario = request.user
        super().save_model(request, obj, form, change)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.status != Venda.StatusVenda.ABERTA:
            return False
        return super().has_delete_permission(request, obj)

    @admin.action(description="Finalizar vendas selecionadas (baixar estoque)")
    def acao_finalizar_vendas(self, request, queryset):
        finalizadas = 0
        for venda in queryset.order_by("id"):
            try:
                finalizar_venda(venda, usuario=request.user)
                finalizadas += 1
            except ValidationError as exc:
                self.message_user(
                    request,
                    f"Venda #{venda.pk}: {'; '.join(exc.messages)}",
                    level=messages.ERROR,
                )
        if finalizadas:
            self.message_user(
                request,
                f"{finalizadas} venda(s) finalizada(s) e baixada(s) do estoque com sucesso.",
                level=messages.SUCCESS,
            )

    @admin.action(description="Cancelar vendas selecionadas (estornar estoque)")
    def acao_cancelar_vendas(self, request, queryset):
        canceladas = 0
        for venda in queryset.order_by("id"):
            try:
                cancelar_venda(venda, usuario=request.user)
                canceladas += 1
            except ValidationError as exc:
                self.message_user(
                    request,
                    f"Venda #{venda.pk}: {'; '.join(exc.messages)}",
                    level=messages.ERROR,
                )
        if canceladas:
            self.message_user(
                request,
                f"{canceladas} venda(s) cancelada(s) com sucesso.",
                level=messages.SUCCESS,
            )

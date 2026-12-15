from django.contrib import admin, messages
from django.core.exceptions import ValidationError

from .models import ItemNotaFiscalEntrada, NotaFiscalEntrada
from .services import cancelar_nota_fiscal, lancar_nota_fiscal


class ItemNotaFiscalEntradaInline(admin.TabularInline):
    model = ItemNotaFiscalEntrada
    extra = 1
    autocomplete_fields = ("produto", "categoria_produto")
    fields = (
        "produto",
        "sku_produto",
        "nome_produto",
        "codigo_barras_produto",
        "categoria_produto",
        "unidade_produto",
        "quantidade",
        "custo_unitario",
        "preco_venda_sugerido",
        "produto_criado_automaticamente",
        "movimentacao_estoque",
    )
    readonly_fields = ("produto_criado_automaticamente", "movimentacao_estoque")

    def _editavel(self, obj):
        return obj is None or obj.status == NotaFiscalEntrada.StatusNota.RASCUNHO

    def has_add_permission(self, request, obj=None):
        return self._editavel(obj)

    def has_change_permission(self, request, obj=None):
        return self._editavel(obj)

    def has_delete_permission(self, request, obj=None):
        return self._editavel(obj)


@admin.register(NotaFiscalEntrada)
class NotaFiscalEntradaAdmin(admin.ModelAdmin):
    list_display = (
        "documento_referencia",
        "tipo_nota",
        "fornecedor",
        "condicao_pagamento",
        "data_emissao",
        "status",
        "mostrar_total",
        "data_entrada",
        "usuario",
    )
    list_select_related = ("fornecedor", "usuario")
    list_filter = ("status", "tipo_nota", "condicao_pagamento", "data_emissao")
    search_fields = ("numero", "chave_acesso", "fornecedor__nome", "descricao_avulsa")
    autocomplete_fields = ("fornecedor",)
    date_hierarchy = "data_emissao"
    readonly_fields = (
        "status",
        "data_entrada",
        "usuario",
        "criado_em",
        "atualizado_em",
    )
    inlines = (ItemNotaFiscalEntradaInline,)
    actions = ("acao_lancar_notas", "acao_cancelar_notas")
    fieldsets = (
        (
            "Nota Fiscal",
            {
                "fields": (
                    "tipo_nota",
                    "fornecedor",
                    "numero",
                    "serie",
                    "chave_acesso",
                    "data_emissao",
                    "descricao_avulsa",
                    "valor_avulso",
                    "observacao",
                )
            },
        ),
        (
            "Financeiro (Contas a Pagar)",
            {
                "fields": (
                    "condicao_pagamento",
                    "forma_pagamento",
                    "quantidade_parcelas",
                    "primeiro_vencimento",
                    "intervalo_dias",
                )
            },
        ),
        (
            "Controle",
            {
                "fields": (
                    "status",
                    "data_entrada",
                    "usuario",
                    "criado_em",
                    "atualizado_em",
                )
            },
        ),
    )

    @admin.display(description="Valor total")
    def mostrar_total(self, obj):
        return f"R$ {obj.valor_total:.2f}"

    def save_model(self, request, obj, form, change):
        if not change:
            obj.usuario = request.user
        super().save_model(request, obj, form, change)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.status != NotaFiscalEntrada.StatusNota.RASCUNHO:
            return False
        return super().has_delete_permission(request, obj)

    @admin.action(description="Lançar notas selecionadas (estoque + financeiro)")
    def acao_lancar_notas(self, request, queryset):
        lancadas = 0
        for nota in queryset.order_by("id"):
            try:
                lancar_nota_fiscal(nota, usuario=request.user)
                lancadas += 1
            except ValidationError as exc:
                self.message_user(
                    request,
                    f"{nota.documento_referencia}: {'; '.join(exc.messages)}",
                    level=messages.ERROR,
                )
        if lancadas:
            self.message_user(
                request,
                f"{lancadas} nota(s) fiscal(is) lançada(s) com sucesso.",
                level=messages.SUCCESS,
            )

    @admin.action(description="Cancelar notas selecionadas (estornar estoque/financeiro)")
    def acao_cancelar_notas(self, request, queryset):
        canceladas = 0
        for nota in queryset.order_by("id"):
            try:
                cancelar_nota_fiscal(nota, usuario=request.user)
                canceladas += 1
            except ValidationError as exc:
                self.message_user(
                    request,
                    f"{nota.documento_referencia}: {'; '.join(exc.messages)}",
                    level=messages.ERROR,
                )
        if canceladas:
            self.message_user(
                request,
                f"{canceladas} nota(s) fiscal(is) cancelada(s) com sucesso.",
                level=messages.SUCCESS,
            )

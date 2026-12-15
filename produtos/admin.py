from django.contrib import admin
from django.db.models import F
from django.urls import reverse
from django.utils.html import format_html

from .models import Categoria, Produto


class EstoqueBaixoFilter(admin.SimpleListFilter):
    title = "estoque baixo"
    parameter_name = "estoque_baixo"

    def lookups(self, request, model_admin):
        return (
            ("sim", "Sim"),
            ("nao", "Não"),
        )

    def queryset(self, request, queryset):
        if self.value() == "sim":
            return queryset.filter(estoque_atual__lte=F("estoque_minimo"))
        if self.value() == "nao":
            return queryset.filter(estoque_atual__gt=F("estoque_minimo"))
        return queryset


@admin.register(Categoria)
class CategoriaAdmin(admin.ModelAdmin):
    list_display = ("nome", "ativo", "criado_em")
    search_fields = ("nome",)
    list_filter = ("ativo",)


@admin.register(Produto)
class ProdutoAdmin(admin.ModelAdmin):
    list_display = (
        "sku",
        "nome",
        "categoria",
        "unidade",
        "preco_custo",
        "preco_venda",
        "estoque_atual",
        "mostrar_estoque_baixo",
        "link_movimentacoes",
        "ativo",
    )
    search_fields = ("nome", "sku", "codigo_barras")
    list_filter = ("ativo", EstoqueBaixoFilter, "categoria", "unidade")
    autocomplete_fields = ("categoria", "fornecedor_padrao")
    readonly_fields = ("estoque_atual", "criado_em", "atualizado_em")
    fieldsets = (
        (
            "Identificação",
            {
                "fields": (
                    "nome",
                    "sku",
                    "codigo_barras",
                    "categoria",
                    "fornecedor_padrao",
                    "descricao",
                )
            },
        ),
        (
            "Preços e Unidade",
            {
                "fields": ("unidade", "preco_custo", "preco_venda"),
            },
        ),
        (
            "Estoque",
            {
                "fields": ("estoque_atual", "estoque_minimo"),
                "description": (
                    "O saldo atual é atualizado automaticamente pelas movimentações de estoque."
                ),
            },
        ),
        (
            "Controle",
            {
                "fields": ("ativo", "criado_em", "atualizado_em"),
            },
        ),
    )

    @admin.display(boolean=True, description="Estoque baixo")
    def mostrar_estoque_baixo(self, obj):
        return obj.estoque_baixo

    @admin.display(description="Histórico")
    def link_movimentacoes(self, obj):
        url = (
            f"{reverse('admin:estoque_movimentacaoestoque_changelist')}"
            f"?produto__id__exact={obj.pk}"
        )
        return format_html('<a href="{}">Movimentações</a>', url)

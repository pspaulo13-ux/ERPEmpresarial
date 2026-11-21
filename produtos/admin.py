from django.contrib import admin

from .models import Categoria, Produto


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
        "ativo",
    )
    search_fields = ("nome", "sku", "codigo_barras")
    list_filter = ("ativo", "categoria", "unidade")
    autocomplete_fields = ("categoria", "fornecedor_padrao")
    readonly_fields = ("criado_em", "atualizado_em")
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

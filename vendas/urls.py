from django.urls import path

from . import views

app_name = "vendas"

urlpatterns = [
    path("", views.lista_vendas, name="lista"),
    path("nova/", views.nova_venda, name="nova"),
    path("pdv/ping/", views.pdv_ping_api, name="pdv_ping"),
    path("pdv/catalogo/", views.pdv_catalogo_api, name="pdv_catalogo"),
    path("pdv/sincronizar/", views.pdv_sincronizar_api, name="pdv_sincronizar"),
    path("pdv/manifest.webmanifest", views.pdv_manifest, name="pdv_manifest"),
    path("pdv/icon.svg", views.pdv_icon, name="pdv_icon"),
    path("pdv/sw.js", views.pdv_sw, name="pdv_sw"),
    path("caixa/", views.caixa_pdv_view, name="caixa"),
    path("caixa/<int:pk>/", views.detalhe_caixa_pdv_view, name="detalhe_caixa"),
    path("<int:pk>/", views.detalhe_venda, name="detalhe"),
    path("<int:pk>/finalizar/", views.finalizar_venda_view, name="finalizar"),
    path("<int:pk>/cancelar/", views.cancelar_venda_view, name="cancelar"),
]

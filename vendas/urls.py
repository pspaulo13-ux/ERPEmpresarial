from django.urls import path

from . import views

app_name = "vendas"

urlpatterns = [
    path("", views.lista_vendas, name="lista"),
    path("nova/", views.nova_venda, name="nova"),
    path("caixa/", views.caixa_pdv_view, name="caixa"),
    path("caixa/<int:pk>/", views.detalhe_caixa_pdv_view, name="detalhe_caixa"),
    path("<int:pk>/", views.detalhe_venda, name="detalhe"),
    path("<int:pk>/finalizar/", views.finalizar_venda_view, name="finalizar"),
    path("<int:pk>/cancelar/", views.cancelar_venda_view, name="cancelar"),
]

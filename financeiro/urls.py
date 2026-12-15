from django.urls import path

from . import views

app_name = "financeiro"

urlpatterns = [
    path("", views.lista_contas_pagar, name="index"),
    path("contas-pagar/", views.lista_contas_pagar, name="contas_pagar"),
    path("contas-pagar/nova/", views.nova_conta_pagar, name="nova_conta_pagar"),
    path(
        "contas-pagar/<int:pk>/editar/",
        views.editar_conta_pagar_view,
        name="editar_conta",
    ),
    path("contas-pagar/<int:pk>/baixar/", views.baixar_conta_view, name="baixar_conta"),
    path("contas-pagar/<int:pk>/cancelar/", views.cancelar_conta_view, name="cancelar_conta"),
    path("contas-receber/", views.lista_contas_receber, name="contas_receber"),
    path(
        "contas-receber/<int:pk>/baixar/",
        views.baixar_conta_receber_view,
        name="baixar_conta_receber",
    ),
    path(
        "relatorio-diario/",
        views.relatorio_recebimentos_view,
        name="relatorio_diario",
    ),
    path("bancos/", views.lista_contas_bancarias, name="bancos"),
    path("conciliacao/", views.conciliacao_bancaria_view, name="conciliacao"),
    path(
        "conciliacao/<int:pk>/conciliar/",
        views.conciliar_movimento_view,
        name="conciliar_movimento",
    ),
    path(
        "conciliacao/<int:pk>/desconciliar/",
        views.desconciliar_movimento_view,
        name="desconciliar_movimento",
    ),
    path(
        "conciliacao/<int:pk>/excluir/",
        views.excluir_movimento_view,
        name="excluir_movimento",
    ),
]

from django.urls import path

from . import views

app_name = "compras"

urlpatterns = [
    path("", views.lista_notas, name="lista"),
    path("nova/", views.nova_nota, name="nova"),
    path("<int:pk>/", views.detalhe_nota, name="detalhe"),
    path("<int:pk>/lancar/", views.lancar_nota_view, name="lancar"),
    path("<int:pk>/cancelar/", views.cancelar_nota_view, name="cancelar"),
]

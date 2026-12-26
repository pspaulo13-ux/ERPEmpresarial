from django.db import migrations


def criar_grupo_caixa_pdv(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Group.objects.get_or_create(name="Caixa PDV")


def remover_grupo_caixa_pdv(apps, schema_editor):
    Group = apps.get_model("auth", "Group")
    Group.objects.filter(name="Caixa PDV").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("vendas", "0003_venda_codigo_offline_venda_criado_offline_em"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.RunPython(criar_grupo_caixa_pdv, remover_grupo_caixa_pdv),
    ]

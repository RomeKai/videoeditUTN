from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('videos', '0027_texto_vaciado_por_el_usuario')]

    operations = [
        migrations.AddField(
            model_name='scheduledpost',
            name='trim_limit_seconds',
            field=models.PositiveIntegerField(blank=True, editable=False, null=True),
        ),
    ]

"""
The style each clip's file was rendered with (VideoClip.rendered_style), so the
project can say that a style saved without rendering is not in its clips yet
(render_outdated). One nullable column, as 0026: on PostgreSQL an ADD COLUMN
without a default only changes the catalog (no table rewrite), and a worker of
the previous release that saves a render without it leaves it as it was.
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('videos', '0027_texto_vaciado_por_el_usuario')]

    operations = [
        migrations.AddField(
            model_name='videoclip',
            name='rendered_style',
            field=models.JSONField(blank=True, editable=False, null=True),
        ),
    ]

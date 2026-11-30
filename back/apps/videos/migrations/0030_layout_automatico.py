"""
El layout `auto` («Automático (IA)», diseño automático por escena) entra en las opciones de
VideoProject.render_layout. Solo cambia `choices`: no toca la tabla.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("videos", "0029_brand_kit_archivos_que_no_se_pueden_usar"),
    ]

    operations = [
        migrations.AlterField(
            model_name="videoproject",
            name="render_layout",
            field=models.CharField(
                choices=[
                    ("fill", "Relleno (Crop Central)"),
                    ("fit", "Ajustar (Bordes Negros)"),
                    ("blurred", "Fondo Borroso"),
                    ("split", "Split Screen (Gaming)"),
                    ("pip", "Picture in Picture"),
                    ("versus", "Versus (2 Personas)"),
                    ("active", "Speaker Dinámico"),
                    ("reaction", "Reacción"),
                    ("cinematic", "Cinemático"),
                    ("podcast", "Podcast (2 Personas)"),
                    ("trending", "Trending"),
                    ("auto", "Automático (IA)"),
                ],
                default="fill",
                max_length=10,
            ),
        ),
    ]

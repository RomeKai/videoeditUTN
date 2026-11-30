# Selección v2: la rúbrica de cada clip y la etapa de uso de `compare_selection`.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("videos", "0029_brand_kit_archivos_que_no_se_pueden_usar"),
    ]

    operations = [
        migrations.AddField(
            model_name="videoclip",
            name="selection_rubric",
            field=models.JSONField(blank=True, editable=False, null=True),
        ),
        migrations.AlterField(
            model_name="aiusagerecord",
            name="stage",
            field=models.CharField(
                choices=[
                    ("prompt_parse", "Prompt-to-Edit parse"),
                    ("transcription", "Transcription"),
                    ("selection", "Selection"),
                    ("seo", "Social metadata"),
                    ("moderation", "Content moderation"),
                    ("selection_eval", "Selection comparison (internal)"),
                ],
                max_length=16,
            ),
        ),
    ]

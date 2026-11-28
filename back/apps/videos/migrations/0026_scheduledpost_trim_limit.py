from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('videos', '0025_scheduledpost_publish_route')]

    operations = [
        migrations.AddField(
            model_name='scheduledpost',
            name='trim_limit_seconds',
            field=models.PositiveIntegerField(blank=True, editable=False, null=True),
        ),
    ]

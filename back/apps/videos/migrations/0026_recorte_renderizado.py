"""
The trim each clip's file was rendered with (VideoClip.rendered_start_time and
rendered_end_time), so publishing checks the file that goes out, not a trim saved
without rendering. Two nullable columns: on PostgreSQL an ADD COLUMN without a
default only changes the catalog (no table rewrite), and a worker of the previous
release that saves a render without them leaves them as they were.
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('videos', '0025_scheduledpost_publish_route')]

    operations = [
        migrations.AddField(
            model_name='videoclip',
            name='rendered_start_time',
            field=models.FloatField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name='videoclip',
            name='rendered_end_time',
            field=models.FloatField(blank=True, editable=False, null=True),
        ),
    ]

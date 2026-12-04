import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0118_tournament_first_board_number"),
    ]

    operations = [
        migrations.AddField(
            model_name="tournament",
            name="name",
            field=models.CharField(
                blank=True,
                db_comment="Optional event name, e.g. 周三晚双人赛; falls back to 第 N 场",
                max_length=80,
            ),
        ),
    ]

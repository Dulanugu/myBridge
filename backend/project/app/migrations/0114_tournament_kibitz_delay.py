from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0113_scoreadjustment_law"),
    ]

    operations = [
        migrations.AlterField(
            model_name="directoraction",
            name="kind",
            field=models.CharField(
                choices=[
                    ("pause", "暂停比赛"),
                    ("resume", "恢复比赛"),
                    ("adjust", "人工改分"),
                    ("clear_adjustment", "撤销改分"),
                    ("view_hand", "查看牌局"),
                    ("import_pbn", "导入 PBN"),
                    ("kibitz_delay", "设置观战延迟"),
                ],
                max_length=32,
            ),
        ),
        migrations.AddField(
            model_name="tournament",
            name="kibitz_delay_seconds",
            field=models.PositiveSmallIntegerField(
                db_comment=(
                    "Spectators see a hand as of this many seconds ago; 0 shows it live. "
                    "Players at the table and directors are never delayed."
                ),
                default=0,
            ),
        ),
    ]

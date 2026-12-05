from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0120_tournament_created_by"),
    ]

    operations = [
        migrations.AddField(
            model_name="tournament",
            name="total_boards_per_pair",
            field=models.PositiveSmallIntegerField(
                blank=True,
                db_comment="How many boards each pair plays in total before the event is over; null means the movement decides",
                null=True,
            ),
        ),
    ]

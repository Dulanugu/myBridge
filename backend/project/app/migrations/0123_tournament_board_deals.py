from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0122_predealtboard"),
    ]

    operations = [
        migrations.AddField(
            model_name="tournament",
            name="board_deals",
            field=models.JSONField(
                blank=True,
                db_comment="The pre-dealt boards this event was created with, frozen so later pool edits cannot change it",
                null=True,
            ),
        ),
    ]

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0117_tournament_room_owner"),
    ]

    operations = [
        migrations.AddField(
            model_name="tournament",
            name="first_board_number",
            field=models.PositiveSmallIntegerField(
                db_comment="The number of the first board dealt in this event; boards run first..first+N-1",
                default=1,
            ),
        ),
    ]
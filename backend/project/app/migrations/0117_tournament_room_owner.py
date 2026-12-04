import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0116_roomseat"),
    ]

    operations = [
        migrations.AddField(
            model_name="tournament",
            name="room_owner",
            field=models.ForeignKey(
                blank=True,
                db_comment="For a private room: the player who created it, and the only one who may set the board count",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="owned_rooms",
                to="app.player",
            ),
        ),
    ]
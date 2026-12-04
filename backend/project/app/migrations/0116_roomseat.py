import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0115_hand_claims"),
    ]

    operations = [
        migrations.CreateModel(
            name="RoomSeat",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "seat",
                    models.CharField(
                        choices=[("N", "北"), ("E", "东"), ("S", "南"), ("W", "西")],
                        max_length=1,
                    ),
                ),
                (
                    "player",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="room_seats",
                        to="app.player",
                    ),
                ),
                (
                    "tournament",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="room_seats",
                        to="app.tournament",
                    ),
                ),
            ],
            options={
                "ordering": ["seat"],
            },
        ),
        migrations.AddConstraint(
            model_name="roomseat",
            constraint=models.UniqueConstraint(
                fields=("tournament", "seat"),
                name="app_roomseat_one_player_per_seat",
            ),
        ),
    ]

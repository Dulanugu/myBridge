import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0121_tournament_total_boards"),
    ]

    operations = [
        migrations.CreateModel(
            name="PreDealtBoard",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("number", models.PositiveSmallIntegerField(unique=True)),
                ("dealer", models.CharField(max_length=1)),
                ("ns_vulnerable", models.BooleanField(default=False)),
                ("ew_vulnerable", models.BooleanField(default=False)),
                ("north_cards", models.CharField(max_length=26)),
                ("east_cards", models.CharField(max_length=26)),
                ("south_cards", models.CharField(max_length=26)),
                ("west_cards", models.CharField(max_length=26)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "ordering": ["number"],
            },
        ),
    ]

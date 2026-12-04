import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0119_tournament_name"),
    ]

    operations = [
        migrations.AddField(
            model_name="tournament",
            name="created_by",
            field=models.ForeignKey(
                blank=True,
                db_comment="Who created this public tournament; may delete it while it has no hands",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="tournaments_i_created",
                to="app.player",
            ),
        ),
    ]

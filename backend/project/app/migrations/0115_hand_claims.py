import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0114_tournament_kibitz_delay"),
    ]

    operations = [
        migrations.AddField(
            model_name="hand",
            name="claim_by",
            field=models.ForeignKey(
                blank=True,
                db_comment="The declarer who offered the claim; NULL when none is pending",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="claims_made",
                to="app.player",
            ),
        ),
        migrations.AddField(
            model_name="hand",
            name="claimed_tricks",
            field=models.PositiveSmallIntegerField(
                blank=True,
                db_comment="Tricks the declarer claims to take, out of 13",
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="hand",
            name="claim_accepted_by",
            field=models.ForeignKey(
                blank=True,
                db_comment="A defender who accepted the claim",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="claims_accepted",
                to="app.player",
            ),
        ),
        migrations.AddField(
            model_name="hand",
            name="claim_accepted_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]

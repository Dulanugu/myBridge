from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0110_director_import_pbn"),
    ]

    operations = [
        migrations.AddField(
            model_name="tournament",
            name="is_private",
            field=models.BooleanField(
                db_comment="Private rooms are joined by invite code and never listed publicly.",
                default=False,
            ),
        ),
        migrations.AddField(
            model_name="tournament",
            name="join_code",
            field=models.CharField(
                blank=True,
                db_comment="Invite code for a private room; NULL for public tournaments.",
                max_length=12,
                null=True,
                unique=True,
            ),
        ),
    ]

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0112_lessonprogress"),
    ]

    operations = [
        migrations.AddField(
            model_name="scoreadjustment",
            name="law",
            field=models.CharField(
                blank=True,
                db_comment=(
                    "Rule cited for the adjustment, e.g. 12C2; empty when none was chosen"
                ),
                default="",
                max_length=32,
            ),
        ),
    ]

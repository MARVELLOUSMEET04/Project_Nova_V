from datetime import datetime


class DateSkill:
    """A skill that returns today's local date and weekday."""

    def execute(self) -> str:
        current_date = datetime.now().strftime("%A, %B %d, %Y")
        return f"Today is {current_date}."

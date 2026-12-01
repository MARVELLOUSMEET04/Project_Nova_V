from datetime import datetime


class TimeSkill:
    """
    A skill that returns the current local time.
    """

    def execute(self) -> str:
        """
        Return the current time as a formatted string.
        """
        current_time = datetime.now().strftime("%I:%M:%S %p")

        return f"The current time is {current_time}."
from ollama import chat


class Brain:
    """
    NOVA's Brain.

    Responsible for communicating with the local AI model.
    """

    def __init__(self, model: str = "qwen2.5:3b"):
        """
        Initialize the Brain with the AI model to use.
        """
        self.model = model

    def think(self, message: str) -> str:
        """
        Send the user's message to the AI model
        and return its response.
        """

        response = chat(
            model=self.model,
            messages=[
                {
                    "role": "user",
                    "content": message
                }
            ]
        )

        return response.message.content
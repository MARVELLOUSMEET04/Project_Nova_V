from app.controllers.pc_controller import PcController


class ComputerSkill:
    """Expose allowlisted desktop actions through NOVA's skill system."""

    def __init__(self, controller: PcController | None = None):
        self.controller = controller or PcController()

    def execute(self, action: str, target: str) -> str:
        if action == "open_app":
            return self.controller.open_app(target)
        if action == "open_folder":
            return self.controller.open_folder(target)
        if action == "open_project_in_vscode":
            return self.controller.open_project_in_vscode()
        if action == "open_website":
            return self.controller.open_website(target)
        if action == "play_youtube":
            return self.controller.play_youtube_video(target)
        raise ValueError("That computer action is not supported.")

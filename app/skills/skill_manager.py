class SkillManager:
    """
    Manages all of NOVA's skills.

    Skills are registered here and can later be
    retrieved and executed by the Brain.
    """

    def __init__(self):
        # Dictionary to store all registered skills
        self.skills = {}

    def register_skill(self, name: str, skill):
        """
        Register a new skill.

        Example:
            register_skill("search", SearchSkill())
        """
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Skill names must be non-empty strings.")
        if not callable(getattr(skill, "execute", None)):
            raise TypeError("A skill must provide a callable execute method.")

        self.skills[name.strip().lower()] = skill

    def get_skill(self, name: str):
        """
        Retrieve a skill by name.

        Returns:
            The skill object if found,
            otherwise None.
        """
        if not isinstance(name, str):
            return None
        return self.skills.get(name.strip().lower())

    def execute_skill(self, name: str, *args, **kwargs):
        """Execute a registered skill through a shared interface."""
        skill = self.get_skill(name)
        if skill is None:
            raise KeyError(f"Skill '{name}' is not registered.")

        execute = getattr(skill, "execute", None)
        if not callable(execute):
            raise TypeError(f"Skill '{name}' does not provide an execute method.")

        return execute(*args, **kwargs)

    def list_skills(self):
        """
        Return a list of all registered skills.
        """
        return list(self.skills.keys())

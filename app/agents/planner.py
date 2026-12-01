"""Small, review-first task planner that never executes the generated plan."""


PLANNER_PROMPT = """You are NOVA's planning assistant. Break the user's goal into a
clear, practical sequence of at most 10 steps. Keep the plan suitable for a
free-first, local-first personal assistant. Identify assumptions and mark steps
that may change files, install software, spend money, expose private data, or
control a device as requiring the user's review before action. Do not claim any
step has been completed. Do not execute tools or actions; return a proposed plan
for the user to review. If key information is missing, state the assumption or
ask one focused question at the end."""


class PlannerAgent:
    """Generate a bounded plan through the Brain's configured AI providers."""

    MAX_GOAL_LENGTH = 1000

    def plan(self, goal: str, generate) -> str:
        if not isinstance(goal, str) or not goal.strip():
            return "Add a goal, for example: `/plan organize my NOVA project notes`."
        goal = goal.strip()
        if len(goal) > self.MAX_GOAL_LENGTH:
            return f"Keep the planning goal under {self.MAX_GOAL_LENGTH} characters."
        message = {"role": "user", "content": f"Create a plan for this goal:\n{goal}"}
        return generate([message], PLANNER_PROMPT)

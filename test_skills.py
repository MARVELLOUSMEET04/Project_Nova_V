from app.skills.calculator_skill import CalculatorSkill
from app.skills.date_skill import DateSkill
from app.skills.skill_manager import SkillManager
from app.skills.system_info_skill import SystemInfoSkill
from app.skills.time_skill import TimeSkill


def main():
    manager = SkillManager()

    manager.register_skill("time", TimeSkill())
    manager.register_skill("date", DateSkill())
    manager.register_skill("calculator", CalculatorSkill())
    manager.register_skill("system_info", SystemInfoSkill())

    print("Registered Demo Skills:")
    print(manager.list_skills())

    print("\n--- Time ---")
    print(manager.execute_skill("time"))

    print("\n--- Date ---")
    print(manager.execute_skill("date"))

    print("\n--- Calculator ---")
    print("18 * (4 + 2) =", manager.execute_skill("calculator", "18 * (4 + 2)"))

    print("\n--- System Info ---")
    print(manager.execute_skill("system_info"))


if __name__ == "__main__":
    main()

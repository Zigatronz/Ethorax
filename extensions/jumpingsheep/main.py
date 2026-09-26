from typing import List


def count_sheep(count: int = 5) -> str:
    # Formats a sequence of sheep jumping over a fence
    if count <= 0:
        return "No sheep to count!"
    if count > 20:
        count = 20

    lines: List[str] = []
    for i in range(1, count + 1):
        lines.append(f"Sheep #{i} jumped over the fence! 🐑")

    return "\n".join(lines)


def open_sheep_gui() -> str:
    # Launches graphical jumping sheep counter window
    from extensions.jumpingsheep.gui import show_sheep_window
    show_sheep_window()
    return "Opened Jumping Sheep GUI interface."
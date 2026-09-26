from datetime import datetime


def get_current_time() -> str:
    # Retrieves and formats current system timestamp
    now = datetime.now()
    formatted_str: str = now.strftime("%Y-%m-%d %H:%M:%S")
    return f"Current date and time: {formatted_str}"
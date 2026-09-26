import sys
from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLineEdit, QTextEdit, 
    QLabel, QFrame, QApplication, QListWidget
)
from PySide6.QtGui import QKeyEvent, QColor, QPalette
from core.chat import ChatManager
from core.LM import LMClient
from core.tools import extract_tool_call
from core.logger import get_logger


class TransparentChatOverlay(QWidget):
    # Signals for overlay lifecycle and tool triggers
    overlay_closed = Signal()

    def __init__(self, chat_manager: ChatManager, lm_client: LMClient) -> None:
        super().__init__()
        self.logger = get_logger()
        self.chat_manager = chat_manager
        self.slm_client = lm_client

        # Setup translucent full-screen frameless window
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        # Setup 500ms SLM speculative debounce timer
        self.debounce_timer = QTimer(self)
        self.debounce_timer.setSingleShot(True)
        self.debounce_timer.setInterval(500)
        self.debounce_timer.timeout.connect(self.run_speculative_slm)

        self.init_ui()

    def init_ui(self) -> None:
        # Root layout taking full screen
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        # Translucent background container frame
        self.bg_frame = QFrame(self)
        self.bg_frame.setStyleSheet("background-color: rgba(15, 15, 20, 0.3);")
        frame_layout = QVBoxLayout(self.bg_frame)
        frame_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # Central launcher card container
        self.card = QFrame(self.bg_frame)
        self.card.setFixedSize(700, 450)
        self.card.setStyleSheet("""
            QFrame {
                background-color: #1E1E24;
                border-radius: 12px;
                border: 1px solid #2A2A35;
            }
        """)
                
        card_layout = QHBoxLayout(self.card)

        # Left Column: Chat output and input
        left_box = QVBoxLayout()

        self.title_label = QLabel("How can I help you?", self.card)
        self.title_label.setStyleSheet("color: #FFFFFF; font-size: 18px; font-weight: bold; border: none;")
        left_box.addWidget(self.title_label)

        self.chat_history_display = QTextEdit(self.card)
        self.chat_history_display.setReadOnly(True)
        self.chat_history_display.setStyleSheet("""
            QTextEdit {
                background-color: #141418;
                color: #D1D1D6;
                border-radius: 8px;
                border: 1px solid #2A2A35;
                font-family: Consolas, monospace;
                padding: 8px;
            }
        """)
        left_box.addWidget(self.chat_history_display)

        self.input_box = QLineEdit(self.card)
        self.input_box.setPlaceholderText("Type a command or ask a question...")
        self.input_box.setStyleSheet("""
            QLineEdit {
                background-color: #141418;
                color: #FFFFFF;
                border-radius: 6px;
                border: 1px solid #3A3A45;
                padding: 10px;
                font-size: 14px;
            }
            QLineEdit:focus {
                border: 1px solid #5E5CE6;
            }
        """)
        self.input_box.textChanged.connect(self.on_text_changed)
        self.input_box.returnPressed.connect(self.on_submit)
        left_box.addWidget(self.input_box)

        card_layout.addLayout(left_box, stretch=3)

        # Right Column: Live speculative tools indicator pane
        right_box = QVBoxLayout()
        right_title = QLabel("Speculative Tools", self.card)
        right_title.setStyleSheet("color: #8E8E93; font-size: 12px; font-weight: bold; border: none;")
        right_box.addWidget(right_title)

        self.tool_indicator_list = QListWidget(self.card)
        self.tool_indicator_list.setStyleSheet("""
            QListWidget {
                background-color: #141418;
                color: #30D158;
                border-radius: 8px;
                border: 1px solid #2A2A35;
                font-size: 11px;
            }
        """)
        right_box.addWidget(self.tool_indicator_list)

        card_layout.addLayout(right_box, stretch=1)
        frame_layout.addWidget(self.card)
        main_layout.addWidget(self.bg_frame)

    def on_text_changed(self, text: str) -> None:
        # Reset 500ms speculative debounce timer on keystroke
        self.debounce_timer.stop()
        if text.strip():
            self.debounce_timer.start()
        else:
            self.tool_indicator_list.clear()

    def run_speculative_slm(self) -> None:
        # Runs lightweight speculative tool matching when typing pauses
        user_query = self.input_box.text().strip()
        if not user_query:
            return

        active_tools = self.chat_manager.ext_manager.get_active_tools()
        self.tool_indicator_list.clear()

        # Simple string/keyword match fallback + speculative tool indicator populate
        for tool in active_tools:
            name = tool.get("name", "")
            desc = tool.get("description", "")
            if name.lower() in user_query.lower() or any(w in desc.lower() for w in user_query.lower().split()):
                self.tool_indicator_list.addItem(f"[ Tool ] {name}")

    def on_submit(self) -> None:
        # Submits chat query to main model execution flow
        text = self.input_box.text().strip()
        if not text:
            return

        if text.lower() == "exit":
            QApplication.quit()
            return

        self.input_box.clear()
        self.debounce_timer.stop()
        self.tool_indicator_list.clear()

        self.chat_history_display.append(f"<b>You:</b> {text}")
        response = self.chat_manager.send_message(text)
        self.chat_history_display.append(f"<b>Ethorax:</b> {response}<br>")

    def mousePressEvent(self, event) -> None:
        # Hide launcher when clicking translucent background outside the central card
        card_rect = self.card.geometry()
        if not card_rect.contains(event.pos()):
            self.hide()
            self.overlay_closed.emit()

    def showEvent(self, event) -> None:
        # Focus input box and center overlay on screen display upon opening
        screen_geo = QApplication.primaryScreen().geometry()
        self.setGeometry(screen_geo)
        self.activateWindow()
        self.raise_()
        self.input_box.setFocus()
        super().showEvent(event)
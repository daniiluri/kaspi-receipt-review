from aiogram.fsm.state import State, StatesGroup


class ReceiptFlowStates(StatesGroup):
    waiting_pdf = State()


class AdminFlowStates(StatesGroup):
    waiting_reject_reason = State()

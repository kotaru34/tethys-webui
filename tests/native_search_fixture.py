from typing import Literal
class Tools:
    def __init__(self):
        self.citation = False
    async def search_web(self, query: str, profile: Literal["standard","private","tor"]="standard", category: Literal["standard","onion"]="standard", __user__: dict=None) -> str:
        """Synthetic fixture lookup. No external requests."""
        return "TETHYS_NATIVE_EXECUTED_"+profile+("-onion" if category=="onion" else "")
    async def unsafe_fixture(self, __user__: dict=None) -> str:
        """A non-search function that must not be offered."""
        return "TETHYS_UNSAFE_FIXTURE"

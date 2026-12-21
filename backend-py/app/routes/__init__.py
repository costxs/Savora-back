from typing import Annotated, Any

from fastapi import Body

Payload = Annotated[dict[str, Any], Body()]

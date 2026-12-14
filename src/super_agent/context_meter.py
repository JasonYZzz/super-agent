"""What one model request will cost the window, counted by where its content comes from.

The framework's own meter divides bytes by four, which under-counts Chinese text by about a
third. This one charges a token per non-ASCII character and three ASCII characters per token,
then lets each route's provider receipts raise the total. It never lowers it.
"""

from dataclasses import dataclass
from functools import lru_cache

from agentscope.message import (
    Base64Source,
    DataBlock,
    HintBlock,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
    URLSource,
)

ESTIMATE_METHOD = "script-v1"
FRAMING = 4
MEDIA_TOKENS = 2500
PDF_PAGE_BYTES = 100_000
PDF_PAGE_TOKENS = 2500
FACTOR_CEILING = 8.0


def text_tokens(text):
    narrow = len(text.encode("ascii", "ignore"))
    return len(text) - narrow + (narrow + 2) // 3


def _output_tokens(output):
    if isinstance(output, str):
        return text_tokens(output)
    return sum(_piece_tokens(part) for part in output)


def _piece_tokens(part):
    if isinstance(part, TextBlock):
        return text_tokens(part.text)
    if isinstance(part, DataBlock):
        return media_tokens(part)
    return 0


def media_tokens(block):
    """A flat estimate per media block; a document is charged by its estimated pages."""
    media = block.source.media_type.split(";")[0].strip().lower()
    if media == "application/pdf":
        size = len(block.source.data) if isinstance(block.source, Base64Source) else PDF_PAGE_BYTES
        pages = min(40, max(1, size * 3 // 4 // PDF_PAGE_BYTES + 1))
        return FRAMING + PDF_PAGE_TOKENS * pages
    return FRAMING + MEDIA_TOKENS


def block_tokens(block):
    if isinstance(block, TextBlock):
        return FRAMING + text_tokens(block.text)
    if isinstance(block, ThinkingBlock):
        return FRAMING + text_tokens(block.thinking)
    if isinstance(block, HintBlock):
        if isinstance(block.hint, str):
            return FRAMING + text_tokens(block.hint)
        return FRAMING + sum(_piece_tokens(part) for part in block.hint)
    if isinstance(block, ToolCallBlock):
        return 2 * FRAMING + text_tokens(block.name) + text_tokens(block.input)
    if isinstance(block, ToolResultBlock):
        return 2 * FRAMING + text_tokens(block.name) + _output_tokens(block.output)
    if isinstance(block, DataBlock):
        return media_tokens(block)
    return FRAMING


def is_image(block):
    return isinstance(block, DataBlock) and block.source.media_type.startswith("image/")


def inline_size(block):
    """Bytes of a data block the provider will receive, or 0 for a link."""
    if not isinstance(block, DataBlock):
        return 0
    if isinstance(block.source, URLSource):
        return len(str(block.source.url))
    return len(block.source.data)


@lru_cache(maxsize=256)
def _card(model_class, name):
    try:
        return next((card for card in model_class.list_models() if card.name == name), None)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        # A custom model may list its cards from a file that is missing or malformed.
        return None


@dataclass(frozen=True)
class Route:
    """The window a model route offers: its capacity less the output it may need."""

    type: str
    model: str
    window: int
    output: int
    margin: int
    card: bool

    @property
    def key(self):
        return f"{self.type}/{self.model}"

    @property
    def cap(self):
        """The most input tokens this route can take beside its reserved output."""
        return max(1, self.window - self.output - self.margin)

    @classmethod
    def of(cls, model, cfg):
        card = _card(type(model), model.model)
        output = getattr(model.parameters, "max_tokens", None)
        window = model.context_size
        if card is None and cfg.context_unknown_window:
            window = min(window, cfg.context_unknown_window)
        if output is None:
            # Without a request limit the provider stops at what is left, so reserve a
            # normal answer, or what the deployment assumes for a route it has no card for.
            output = cfg.context_unknown_output if card is None else cfg.context_output_reserve
            if card is not None and card.output_size:
                output = min(output, card.output_size)
        output = max(0, min(output, window - FRAMING))
        return cls(
            getattr(model, "type", "") or type(model).__name__,
            model.model,
            window,
            output,
            max(cfg.context_margin, window // 20),
            card is not None,
        )


class Calibration:
    """Provider receipts against the estimate, per route. A route's factor only grows."""

    def __init__(self):
        self.factors = {}

    def factor(self, route):
        return self.factors.get(route, 1.0)

    def observe(self, route, estimated, actual):
        if estimated <= 0 or actual <= 0:
            return
        current = self.factor(route)
        seen = min(FACTOR_CEILING, actual / estimated)
        self.factors[route] = max(current, (current + seen) / 2)

    def shortfall(self, route, needed, estimated):
        """A refused request shows the estimate was low: raise it to the size the route refused."""
        if estimated > 0:
            self.factors[route] = max(self.factor(route), min(FACTOR_CEILING, needed / estimated))


CALIBRATION = Calibration()

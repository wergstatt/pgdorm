from dataclasses import dataclass

EXPRESSIONS = ("neutral", "happy", "worried", "smug")


@dataclass(frozen=True, kw_only=True, slots=True)
class Character:
    key: str
    name: str
    emoji: str
    role: str
    represents: str
    voice: str
    aliases: tuple[str, ...] = ()
    expressions: tuple[str, ...] = EXPRESSIONS

    def avatar(self, expression: str = "neutral") -> str:
        return f"art/cast/{self.key}-{expression}.svg"


CAST: tuple[Character, ...] = (
    Character(
        key="maya",
        name="Maya",
        emoji="👩‍💻",
        role="Night-shift backend developer, two weeks out of university",
        represents="You, the reader",
        voice=(
            "Curious, determined, asks the questions a beginner would. "
            "Learns fast, jokes under pressure."
        ),
    ),
    Character(
        key="jumbo",
        name="Jumbo",
        emoji="🐘",
        role="Jumbo Kalahari, a polite five-ton Savanna elephant with a brass suitcase",
        represents="Your first real user",
        voice="Formal, gracious, slightly too heavy for most furniture.",
        aliases=("Jumbo Kalahari",),
    ),
    Character(
        key="manny",
        name="Manny",
        emoji="🦣",
        role="Manny Pleistocene, an eight-ton woolly mammoth who always wants the top bunk",
        represents="Edge cases and heavy data",
        voice="Enthusiastic, enormous, convinced every rule has an exception for mammoths.",
        aliases=("Manny Pleistocene",),
    ),
    Character(
        key="pip",
        name="Pip",
        emoji="🐘",
        role="Pip Kinabatangan, a Bornean pygmy elephant who changes her mind a lot",
        represents="Partial updates and fickle customers",
        voice="Chatty, indecisive, edits her profile twice per sentence.",
        aliases=("Pip Kinabatangan",),
    ),
    Character(
        key="management",
        name="Management",
        emoji="📝",
        role="Never seen. Communicates only through increasingly urgent sticky notes",
        represents="Requirements (and deadlines)",
        voice="Sticky notes only. Short sentences. Occasional ALL CAPS.",
        aliases=("Sticky note",),
        expressions=("neutral",),
    ),
    Character(
        key="ferris",
        name="Ferris",
        emoji="🦀",
        role="Ferris the Rust Crab, who lives in the humming basement server room",
        represents="pgdorm's Rust core and PostgreSQL wire protocol",
        voice="Precise, nerdy, speaks in round trips and protocol messages. Secretly proud.",
        aliases=("Ferris the Crab",),
    ),
    Character(
        key="panda",
        name="Panda",
        emoji="🐼",
        role="A cheerful Giant Panda from Legacy Finance who loves CSV exports",
        represents="Naive patterns we all wrote once (never a real product)",
        voice="Well-meaning, always has a plan, the plan always involves a for-loop.",
        aliases=("The Panda", "Legacy Panda"),
    ),
    Character(
        key="polar",
        name="Polar Bear",
        emoji="🐻‍❄️",
        role="An analytics team from the Arctic office",
        represents="Polars DataFrames",
        voice="Cool, fast, multi-threaded. Refuses to touch rows one at a time.",
        aliases=("Polar Bears",),
    ),
    Character(
        key="duck",
        name="Duck",
        emoji="🦆",
        role="A flock of auditors who carry their own pocket database",
        represents="DuckDB",
        voice="Brisk, embedded, quacks in SQL. Packs everything into Parquet.",
        aliases=("Ducks",),
    ),
    Character(
        key="moby",
        name="Moby",
        emoji="🐳",
        role="Moby the Whale, who ships a fresh PostgreSQL in a container on request",
        represents="Docker and testcontainers",
        voice="Calm, enormous, unbothered. Brings disposable databases like others bring snacks.",
        aliases=("Moby the Whale",),
    ),
    Character(
        key="rocco",
        name="Rocco",
        emoji="🦏",
        role="Rocco the Bouncer, a rhino who runs the connection door in Porto",
        represents="PgBouncer in transaction pooling mode",
        voice="Friendly, efficient, forgets you completely the moment your transaction ends.",
        aliases=("Rocco the Bouncer",),
    ),
)

NARRATOR = "narrator"


def character(name_or_key: str) -> Character | None:
    needle = name_or_key.strip().casefold()
    for c in CAST:
        names = (c.key, c.name, *c.aliases)
        if any(needle == n.casefold() for n in names):
            return c
    return None

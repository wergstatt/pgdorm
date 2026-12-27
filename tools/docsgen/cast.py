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
        key="bram",
        name="Bram",
        emoji="🦣",
        role="Bram Pleistocene, an eight-ton woolly mammoth who always wants the top bunk",
        represents="Edge cases and heavy data",
        voice="Enthusiastic, enormous, convinced every rule has an exception for mammoths.",
        aliases=("Bram Pleistocene",),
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
        key="otis",
        name="Otis",
        emoji="🦛",
        role=(
            "Otis the Hippo, who runs the humming basement boiler, "
            "wire pipes, and isolated test tanks"
        ),
        represents=(
            "pgdorm's 1-RTT psycopg binary pipeline, wire traces, and isolated test databases"
        ),
        voice=(
            "Calm, precise, speaks in round trips and protocol frames. "
            "Brings disposable PostgreSQL test tanks like others bring snacks."
        ),
        aliases=("Otis the Hippo",),
    ),
    Character(
        key="gerald",
        name="Gerald",
        emoji="🦒",
        role=(
            "Gerald the Giraffe from Head-Office Legacy Finance, "
            "who loves CSV exports and spreadsheet macros"
        ),
        represents="Well-meaning naive patterns we all wrote once",
        voice=(
            "Enthusiastic, head in the clouds, always has a plan, "
            "and the plan always involves a for-loop."
        ),
        aliases=("Gerald the Giraffe", "Legacy Gerald"),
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

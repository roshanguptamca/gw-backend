from .examples import EXAMPLES

# The expected answers stay on the server. Lesson slugs are permanent progress keys.
LEVELS = (
    (
        "first-steps",
        "First Steps",
        "Eerste stappen",
        (
            (
                "lower-beads",
                "Meet the lower beads",
                "Leer de onderste kralen kennen",
                "Move lower beads toward the bar. Each adds one.",
                "Schuif onderste kralen naar de balk. Elke kraal telt voor één.",
                "Show 3",
                "Maak 3",
                3,
            ),
            (
                "upper-bead",
                "Meet the five bead",
                "Leer de vijfkraal kennen",
                "Move the upper bead toward the bar to count five.",
                "Schuif de bovenste kraal naar de balk. Die telt voor vijf.",
                "Show 5",
                "Maak 5",
                5,
            ),
            (
                "combine-beads",
                "Make a number",
                "Maak een getal",
                "Make six with one upper bead and one lower bead.",
                "Maak zes met één bovenste en één onderste kraal.",
                "Show 8",
                "Maak 8",
                8,
            ),
            (
                "clear-the-frame",
                "Reset to zero",
                "Terug naar nul",
                "Move every bead away from the bar to reset the frame.",
                "Schuif alle kralen van de balk weg om opnieuw te beginnen.",
                "Show 0",
                "Maak 0",
                0,
            ),
        ),
    ),
    (
        "beginner",
        "Beginner",
        "Beginner",
        (
            (
                "tens-and-ones",
                "Tens and ones",
                "Tientallen en eenheden",
                "The rightmost rod shows ones. The rod to its left shows tens.",
                "De rechterstaaf toont eenheden. De staaf links ervan toont tientallen.",
                "Show 42",
                "Maak 42",
                42,
            ),
            (
                "add-without-exchange",
                "Add without exchanging",
                "Optellen zonder inwisselen",
                "Set 21. Move two more ones toward the bar to add 2.",
                "Zet 21. Schuif nog twee eenheden naar de balk om 2 op te tellen.",
                "31 + 2",
                "31 + 2",
                33,
            ),
            (
                "exchange-five",
                "Exchange for five",
                "Wissel voor vijf",
                "To add 1 to 4, move the five bead in and move the four lower beads out.",
                "Om 1 bij 4 op te tellen, schuif je de vijfkraal naar de balk en de vier onderste kralen weg.",
                "4 + 2",
                "4 + 2",
                6,
            ),
            (
                "exchange-ten",
                "Cross ten",
                "Over het tiental",
                "To add 1 to 9, add a ten on the next rod and clear the ones.",
                "Om 1 bij 9 op te tellen, zet je één tiental op de volgende staaf en maak je de eenheden leeg.",
                "19 + 1",
                "19 + 1",
                20,
            ),
        ),
    ),
    (
        "intermediate",
        "Intermediate",
        "Gevorderd",
        (
            (
                "borrow-ten",
                "Borrow a ten",
                "Leen een tiental",
                "For 42 − 8, take away one ten and add back two ones.",
                "Voor 42 − 8 haal je één tiental weg en tel je twee eenheden terug.",
                "63 − 8",
                "63 − 8",
                55,
            ),
            (
                "add-hundreds",
                "Add across rods",
                "Optellen over meerdere staven",
                "Start with 268. Add 40 by adding 50 and subtracting 10, or by adding 100 and subtracting 60.",
                "Begin met 268. Tel 40 op door 50 op te tellen en 10 af te trekken, of 100 op te tellen en 60 af te trekken.",
                "268 + 47",
                "268 + 47",
                315,
            ),
            (
                "equal-groups",
                "Multiply in equal groups",
                "Vermenigvuldig in gelijke groepen",
                "To find 14 × 3, add 14 three times on the frame.",
                "Voor 14 × 3 tel je drie keer 14 op het telraam op.",
                "16 × 4",
                "16 × 4",
                64,
            ),
            (
                "split-groups",
                "Divide into equal groups",
                "Verdeel in gelijke groepen",
                "To divide 48 by 4, split 40 and 8 into four groups. Each group gets 10 and 2.",
                "Om 48 door 4 te delen, verdeel je 40 en 8 over vier groepen. Elke groep krijgt 10 en 2.",
                "84 ÷ 4",
                "84 ÷ 4",
                21,
            ),
        ),
    ),
    (
        "advanced",
        "Advanced",
        "Expert",
        (
            (
                "partial-products",
                "Multiply by place value",
                "Vermenigvuldig per plaatswaarde",
                "Split 23 × 14 into 23 × 10 and 23 × 4. Add the partial products.",
                "Splits 23 × 14 in 23 × 10 en 23 × 4. Tel de deelproducten op.",
                "24 × 16",
                "24 × 16",
                384,
            ),
            (
                "partial-quotients",
                "Divide in chunks",
                "Delen in stappen",
                "For 156 ÷ 12, take away 120 first. The remaining 36 makes three more groups.",
                "Voor 156 ÷ 12 haal je eerst 120 weg. Met de overige 36 maak je nog drie groepen.",
                "288 ÷ 12",
                "288 ÷ 12",
                24,
            ),
            (
                "mixed-operations",
                "Solve a mixed expression",
                "Los een gemengde som op",
                "Finish the multiplication first, then adjust the bead total with addition or subtraction.",
                "Vermenigvuldig eerst. Pas daarna het totaal op het telraam aan door op te tellen of af te trekken.",
                "(24 × 12) − 19",
                "(24 × 12) − 19",
                269,
            ),
            (
                "mental-frame",
                "Picture the frame",
                "Stel je het telraam voor",
                "Keep your hands still and picture each rod changing. Enter the final number to check it.",
                "Houd je handen stil en stel je voor hoe elke staaf verandert. Voer het eindgetal in om het te controleren.",
                "128 + 47 − 39",
                "128 + 47 − 39",
                136,
            ),
        ),
    ),
)
ANSWERS = {lesson[0]: lesson[-1] for _, _, _, lessons in LEVELS for lesson in lessons}


def catalog():
    return [
        {
            "id": key,
            "title": {"en": en, "nl": nl},
            "lessons": [
                {
                    "id": lesson[0],
                    "title": {"en": lesson[1], "nl": lesson[2]},
                    "instruction": {"en": lesson[3], "nl": lesson[4]},
                    "question": {"en": lesson[5], "nl": lesson[6]},
                    "example": dict(zip(("en", "nl"), EXAMPLES[lesson[0]], strict=True)),
                }
                for lesson in lessons
            ],
        }
        for key, en, nl, lessons in LEVELS
    ]

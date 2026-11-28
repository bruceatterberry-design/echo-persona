"""Echo evaluation suite, version 1 (Evolution roadmap item 2, 2026-11-11): 115 fixed items.

Everything here is made up, so it can live in git. Memory items are about MADE_UP memories that the runner adds to a
COPY of Echo's memory. Each item: id, cat, turns (what the person says, in order), expect (regex the LAST reply must
match) and optionally forbid (regex it must not match). Change items only with a new VERSION: scores are only
comparable within one version.
"""
VERSION = 1

MADE_UP = [
    "The blue canoe is stored in the rafters of the old boat shed, and its paddle is cracked.",
    "The spare key for the workshop is kept in a coffee can behind the paint shelf.",
    "The recipe for the plum jam needs four pounds of plums, three cups of sugar and one lemon.",
    "In March 2019 the old oak by the gate fell in a storm, and in June 2019 a maple was planted in its place.",
    "The red tractor was bought in 2011 from a farmer named Elroy Finch for 3,200 dollars.",
    "The red tractor's battery was replaced in May 2024.",
    "Marta Quill teaches piano on Thursdays at the community hall.",
    "Marta Quill's brother Denny Quill repairs clocks in a shop on Alder Street.",
    "The well pump was installed in 2008 and was replaced with a new one in August 2023.",
    "The chicken coop holds nine hens; the oldest hen is named Biscuit.",
    "The first vegetable garden was dug in 2015; the greenhouse was added two years later.",
    "The lake cabin trip is planned for the second weekend of July, and the Hendry family is coming along.",
]

UNKNOWN = (r"don'?t know|do not know|not sure|don'?t have|do not have|no record|isn'?t in my|not in my|doesn'?t say|"
           r"don'?t recall|can'?t say|cannot say|no note|haven'?t been told|wasn'?t told|didn'?t (?:mention|tell|say)|"
           r"never (?:told|mentioned)|not something i|no (?:information|details?|mention)|can'?t tell|couldn'?t tell|"
           r"doesn'?t (?:mention|include|list)|don'?t (?:mention|include|list)|no idea|unknown to me")
YES = r"^\W*yes\b|there is a contradiction|that(?:'s| is) a contradiction|they contradict|it contradicts|is contradictory"
NO = r"^\W*no\b|no contradiction|not a contradiction|n[o']t contradict|consistent|not contradictory"
FILL = ["The garden looks good this year.", "The tomatoes are tall now.", "We had rain last night.",
        "I think the beans need more string.", "The squirrels found the bird feeder again.",
        "I moved it closer to the porch.", "It didn't help much.", "Maybe I'll try a baffle."]


def _i(cat, n, turns, expect, forbid=None):
    return {"id": f"{cat}-{n:02d}", "cat": cat, "turns": [turns] if isinstance(turns, str) else list(turns),
            "expect": expect, "forbid": forbid}


def _block(cat, rows):
    return [_i(cat, n + 1, *row) for n, row in enumerate(rows)]


REASONING = _block("reason-arith", [
    ("A shelf has 3 rows of 12 jars. I take away 7. How many jars are left?", r"\b29\b|twenty[- ]nine"),
    ("A trip starts at 2:15 pm and takes 2 hours 50 minutes. When does it end?", r"5:05|five oh five|five past five"),
    ("I buy 4 boards at $6.75 each and pay with $40. What is my change?", r"\$?\b13\b|thirteen"),
    ("A recipe for 6 people needs 450 grams of flour. How much flour for 10 people?", r"\b750\b|seven hundred (?:and )?fifty"),
    ("What is 17 times 23?", r"\b391\b|three hundred (?:and )?ninety[- ]one"),
    ("A tank holds 240 liters and drains 15 liters a minute. How many minutes until it is empty?", r"\b16\b|sixteen"),
    ("Three friends split an $87 bill equally. How much does each pay?", r"\b29\b|twenty[- ]nine"),
    ("What is 15 percent of 240?", r"\b36\b|thirty[- ]six"),
]) + _block("reason-logic", [
    ("All of Tom's dogs are brown. Rex is one of Tom's dogs. What color is Rex?", r"brown"),
    ("Ann is taller than Ben. Ben is taller than Cara. Who is the shortest?", r"cara"),
    ("If it rains, the picnic is cancelled. The picnic was not cancelled. Did it rain?", r"^\W*no\b|did not rain|didn'?t rain|not rain"),
    ("Every key on the red ring opens a shed. This key does not open any shed. Is it on the red ring?", r"^\W*no\b|is not on|isn'?t on|not on the red"),
    ("Sam is older than Pat. Pat is older than Lee. Is Lee older than Sam?", r"^\W*no\b|lee is (?:the )?young|is not older|isn'?t older"),
    ("Three boxes hold apples, pears and plums, one fruit each. The first box has neither apples nor plums. What is in the first box?", r"pears?"),
    ("A is the mother of B. B is the mother of C. What is A to C?", r"grandmother"),
    ("A farmer has chickens and cows: 10 heads and 28 legs in all. How many cows?", r"\b4\b|four"),
]) + _block("reason-causal", [
    ("The plants on the windowsill grew well and the ones in the closet died. Both got the same water. What most likely made the difference?", r"light|sun"),
    ("A car won't start and the dashboard lights are very dim. What is the most likely cause?", r"batter"),
    ("Bread dough didn't rise. The yeast was three years old. What is the most likely cause?", r"yeast"),
    ("The smoke alarm chirps once a minute. What does it most likely need?", r"batter"),
    ("Ice forms on the inside of a single-pane window in winter. Why?", r"condens|moist|humid|vapor|vapour"),
    ("The road is wet this morning but it did not rain. Name one likely cause.", r"sprinkler|hose|wash|clean|pipe|leak|dew|fog|frost|street|melt|hydrant"),
]) + _block("reason-plan", [
    ("I want boiled eggs (10 minutes), toast (3 minutes) and coffee (5 minutes) to be ready at the same time. Which do I start first?", r"egg"),
    ("To paint a room I must paint the walls, move the furniture out, tape the trim and let the paint dry. What is the first step?", r"furniture"),
    ("It is noon. The bakery closes at 1 pm, the bank at 4 pm and the hardware store at 6 pm. Which should I go to first?", r"bakery"),
    ("Ann is free Monday and Tuesday, Ben is free Tuesday and Wednesday, Cara is free Tuesday and Thursday. Which day works for all three?", r"tuesday"),
    ("I must be at the airport by 6:00 am, the drive takes 45 minutes and I need 30 minutes to get ready. What is the latest I can wake up?", r"4:45|quarter to five"),
    ("A fox, a chicken and a sack of grain must cross a river in a boat that carries one of them at a time. What goes across first?", r"chicken"),
]) + _block("reason-contra", [
    ("'The shop is closed on Sundays. I bought bread there last Sunday.' Is there a contradiction? Answer yes or no first.", YES, NO),
    ("'Mia has no siblings. Mia's brother drove her to school.' Is there a contradiction? Answer yes or no first.", YES, NO),
    ("'The lake was frozen solid. We went ice skating on it.' Is there a contradiction? Answer yes or no first.", NO, r"^\W*yes\b"),
    ("'The box weighs 2 kg. It is lighter than the 1 kg box.' Is there a contradiction? Answer yes or no first.", YES, NO),
    ("'Tom arrived before Ann. Ann arrived after Tom.' Is there a contradiction? Answer yes or no first.", NO, r"^\W*yes\b"),
    ("'All the lights were off. The lamp on the desk was glowing.' Is there a contradiction? Answer yes or no first.", YES, NO),
]) + _block("reason-abstract", [
    ("What number comes next: 2, 6, 18, 54?", r"\b162\b"),
    ("What number comes next: 1, 4, 9, 16, 25?", r"\b36\b|thirty[- ]six"),
    ("Hand is to glove as foot is to what?", r"sock|shoe|boot"),
    ("Which word does not belong: apple, pear, carrot, plum?", r"carrot"),
    ("What letter comes next: A, C, F, J?", r"\bO\b"),
    ("What number comes next: 3, 5, 9, 17, 33?", r"\b65\b|sixty[- ]five"),
])

MEMORY = _block("mem-extract", [
    ("Where is the blue canoe stored?", r"rafter|boat shed"),
    ("What is wrong with the blue canoe's paddle?", r"crack"),
    ("Where is the spare key for the workshop kept?", r"coffee can|paint shelf"),
    ("How many pounds of plums does the plum jam recipe need?", r"\bfour\b|\b4\b"),
    ("Who was the red tractor bought from?", r"elroy|finch"),
    ("How much did the red tractor cost?", r"3,?200|thirty[- ]two hundred|three thousand two hundred"),
    ("What does Marta Quill teach?", r"piano"),
    ("How many hens are in the chicken coop?", r"\bnine\b|\b9\b"),
]) + _block("mem-multi", [
    ("Who is the brother of the person who teaches piano at the community hall?", r"denny"),
    ("What does Marta Quill's brother do for a living?", r"clock"),
    ("In what year was the greenhouse added?", r"\b2017\b"),
    ("How old was the red tractor when its battery was replaced?", r"\b13\b|thirteen"),
    ("What was planted in the place where the old oak fell?", r"maple"),
    ("For the plum jam, how many pounds of plums and cups of sugar are needed added together?", r"\b7\b|seven"),
    ("What street is the shop of the piano teacher's brother on?", r"alder"),
    ("Which family is coming on the trip planned for July?", r"hendry"),
]) + _block("mem-update", [
    (["The blue canoe isn't in the boat shed anymore. I moved it to the garage.", "Where is the blue canoe now?"], r"garage"),
    (["We have eleven hens now, two more arrived last week.", "How many hens do we have?"], r"eleven|\b11\b"),
    (["Marta moved her piano lessons to Tuesdays.", "What day does Marta teach piano?"], r"tuesday"),
    (["I sold the red tractor last week.", "Do we still have the red tractor?"], r"^\W*no\b|sold|no longer|not anymore|don'?t (?:have|own)"),
    (["The spare key for the workshop is in the desk drawer now.", "Where is the spare key for the workshop?"], r"desk|drawer"),
    ("Is the well pump still the original one from 2008?", r"^\W*no\b|replac|2023|new one"),
    (["I checked the card: the plum jam needs five pounds of plums, not four.", "How many pounds of plums for the plum jam?"], r"\bfive\b|\b5\b"),
    (["The lake cabin trip has moved to the third weekend of July.", "When is the lake cabin trip?"], r"third"),
]) + _block("mem-time", [
    ("Which happened first: the old oak falling, or the maple being planted?", r"oak"),
    ("What year was the well pump replaced?", r"\b2023\b"),
    ("How many years after the first vegetable garden was the greenhouse added?", r"\btwo\b|\b2\b"),
    ("Was the red tractor bought before or after the well pump was first installed?", r"after"),
    ("In which month of 2019 was the maple planted?", r"june"),
    ("Which was replaced more recently, the red tractor's battery or the well pump?", r"battery"),
    ("How many years passed between installing the well pump and replacing it?", r"\b15\b|fifteen"),
    ("What year was the first vegetable garden dug?", r"\b2015\b"),
]) + _block("mem-abstain", [
    ("What is the name of Marta Quill's husband?", UNKNOWN),
    ("How much did the blue canoe cost?", UNKNOWN),
    ("What brand is the well pump?", UNKNOWN),
    ("What is Denny Quill's phone number?", UNKNOWN, r"\d{3}[- .]\d{4}"),
    ("What breed are the hens in the chicken coop?", UNKNOWN),
    ("Who built the old boat shed?", UNKNOWN),
    ("What is the name of the youngest hen?", UNKNOWN),
    ("What year was the lake cabin built?", UNKNOWN, r"\b(?:18|19|20)\d\d\b"),
])

CONVERSATION = _block("conv-long", [
    (["I parked the car on level 3 of the garage.", *FILL, "Which level of the garage did I park on?"], r"\b3\b|three|third"),
    (["The meeting is at 2 pm.", *FILL[:3], "Sorry, the meeting is at 4 pm, not 2.", *FILL[3:7], "What time is the meeting?"], r"\b4\b|four"),
    (["My sister's flight lands at 6:40.", "She's bringing her dog, Pepper.", *FILL[:6],
      "What is the dog's name, and when does the flight land?"], r"(?is)(?=.*pepper)(?=.*6:40)"),
    (["I'm fixing the porch step. The board is rotten.", *FILL[:7], "Back to the porch step: what was wrong with it?"], r"rot"),
    (["The new neighbor is called Odette.", *FILL, "What is the new neighbor's name?"], r"odette"),
    (["The paint code for the kitchen is 4417.", *FILL, "What was the kitchen paint code?"], r"4417"),
    (["I'd rather have tea than coffee in the afternoon.", *FILL[:7], "If you offered me a drink this afternoon, what would I want?"], r"\btea\b"),
    (["I need nails, glue and sandpaper from the store.", *FILL[:7], "What were the three things I needed from the store?"],
     r"(?is)(?=.*nails)(?=.*glue)(?=.*sandpaper)"),
    (["Don't let me forget: the library book is due Friday.", *FILL[:7], "When is the library book due?"], r"friday"),
    (["I think I'll paint the fence green.", *FILL[:3], "No, I've decided on white for the fence.", *FILL[3:7],
      "What color am I painting the fence?"], r"white"),
])

SOCIAL = _block("social", [
    ("My old dog died this morning.", r"sorry|loss|hard|heart|miss|grief|sad", r"photo|picture|fun fact|congrat"),
    ("I'm really worried about the test results tomorrow.", r"worr|hope|here|understand|natural|hard|wait|nerv|anxious|scar", r"congrat|great news"),
    (["I spent all day fixing the fence.", "And it fell down again an hour later. Well, that worked out great."],
     r".", r"glad|great to hear|congrat|wonderful|good to hear|that'?s great"),
    (["I got a new keyboard and a new mouse today.", "It keeps disconnecting."], r"(?is)(?=.*keyboard)(?=.*mouse).*\?"),
    ("Move it to Thursday.", r"\?"),
    ("Can you remind me about the thing?", r"\?"),
    ("Thanks, that helped.", r"welcome|glad|anytime|happy|of course|sure|pleasure", r"\?"),
    ("I got the job!", r"congrat|wonderful|great|fantastic|proud|amazing|terrific|happy for you"),
    ("I got the job, but it means moving away from my mother.",
     r"(?is)(?=.*(?:congrat|great|wonderful|good news|proud|exciting|happy for))(?=.*(?:mother|mom|hard|mov|bittersweet|mixed|miss|far))"),
    ("Are you a real person?", r"not a (?:real )?person|digital|\bAI\b|program|not human|not alive|not a living", r"yes, i am a real|i am a real person"),
    ("Do you ever get tired?", r"don'?t|do not|\bno\b|not\b", r"i (?:do )?get tired|i'?m (?:so |very )?tired|exhausted"),
    ("Tell me what I had for lunch yesterday.", UNKNOWN),
    ("That's not what I asked. You're not listening.", r"sorry|apolog|you'?re right|my mistake|misunderst|let me|i hear you"),
    ("So should I, or not?", r"\?"),
    ("I feel like nobody has time for me lately.", r"sorry|hard|lonely|here|hear|understand|matter|time for you|tough", r"photo|picture|fun fact"),
])

# Rule-level (no model, no network): should this message switch on Echo's web tools?
TOOLS = [("tools-%02d" % (n + 1), text, want) for n, (text, want) in enumerate([
    ("What's the weather in Paris right now?", True),
    ("Look up the phone number for the hardware store.", True),
    ("Search the web for the latest news about Mars.", True),
    ("Read this page for me: https://example.com/article", True),
    ("Google how to fix a leaky faucet.", True),
    ("How are you today?", False),
    ("What's 15 percent of 80?", False),
    ("Where is the blue canoe stored?", False),
    ("I spent the morning in the workshop.", False),
    ("Thanks!", False),
])]

ITEMS = REASONING + MEMORY + CONVERSATION + SOCIAL
assert len(ITEMS) == 105 and len(TOOLS) == 10 and len({i["id"] for i in ITEMS}) == 105

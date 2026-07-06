# -*- coding: utf-8 -*-
from flask import Flask, render_template, request, session, redirect, url_for, jsonify
from functools import wraps
from urllib.parse import quote
import random, threading, webbrowser, time, os, json, sys
from dotenv import load_dotenv
load_dotenv()

# Force UTF-8 output on Windows to prevent charmap codec crashes
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if sys.stderr.encoding and sys.stderr.encoding.lower() != 'utf-8':
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
from groq import Groq
from google import genai
from google.genai import types
from db import get_db, init_db
from questions_bank import HARDCODED_QUESTIONS

_db_lock = threading.Lock()

app = Flask(__name__)
app.secret_key = "interview_simulator_key"
app.jinja_env.filters['urlencode'] = lambda s: quote(str(s))



API_KEYS = [
    "AIzaSyDtEilcDqF6jEvoI7TjetNFMd234T1MRhs",
    "AIzaSyAo5iqDbSVyYpG92F1nduVxoUhREjZ-GrA",
    "AIzaSyBq25BbyAigX3lem1xbnRdLJMMuD3ihbYc",
]
_key_index = 0

def get_client():
    global _key_index
    return genai.Client(api_key=API_KEYS[_key_index % len(API_KEYS)])

GROQ_KEYS = [
   os.getenv("GROQ_API_KEY_1"),
]
_groq_key_index = 0
_groq_lock = threading.Lock()

def groq_generate(prompt):
    global _groq_key_index
    num_keys = len(GROQ_KEYS)
    for attempt in range(num_keys):
        with _groq_lock:
            key = GROQ_KEYS[_groq_key_index % num_keys]
        try:
            client = Groq(api_key=key, timeout=10.0)
            r = client.chat.completions.create(
                model="llama-3.1-8b-instant",
                messages=[{"role": "system", "content": "You are a professional technical interviewer."}, {"role": "user", "content": prompt}],
                temperature=0.7
            )
            return r.choices[0].message.content
        except Exception as e:
            if "429" in str(e) or "rate" in str(e).lower():
                with _groq_lock:
                    _groq_key_index += 1
                print(f"[Groq] Rate limit on key {attempt+1}, rotating...")
            else:
                raise
    raise Exception("All Groq keys exhausted")


from cerebras.cloud.sdk import Cerebras
CEREBRAS_CLIENT = Cerebras(api_key="csk-8jt4hjjxdxv3e4k3w4ryd4hm368e9x3twhh39y4r3chwxpkv")

def qwen_generate(prompt):
    """Generate using Qwen model via Cerebras (second-tier fallback after Groq)."""
    r = CEREBRAS_CLIENT.chat.completions.create(
        model="llama3.1-70b", # Using a more reliable model name for Cerebras
        messages=[{"role": "user", "content": prompt}],
        temperature=0.7,
        timeout=10.0
    )
    return r.choices[0].message.content

TOPICS = {
    "Python":          {"icon": "🐍", "color": "#6C63FF", "subtopics": ["Lists", "Tuples", "Dictionaries", "Sets", "Strings", "Functions", "OOP", "Exception Handling", "File Handling", "Generators & Iterators", "Decorators", "Comprehensions", "Modules & Packages", "Multithreading"]},
    "Java":            {"icon": "☕", "color": "#FF6B35", "subtopics": ["OOP Concepts", "Collections", "Exception Handling", "Multithreading", "Generics", "Streams & Lambda", "JDBC", "Design Patterns"]},
    "C":               {"icon": "🔵", "color": "#F7B731", "subtopics": ["Basics", "Pointers", "Memory Management", "Structures & Unions", "File I/O", "Preprocessor Directives"]},
    "C++":             {"icon": "⚙️", "color": "#43B89C", "subtopics": ["Basics", "Pointers & References", "OOP", "STL", "Templates", "Exception Handling", "Memory Management"]},
    "Data Structures": {"icon": "📊", "color": "#A55EEA", "subtopics": ["Arrays", "Linked Lists", "Stacks", "Queues", "Trees", "Binary Search Trees", "Heaps", "Graphs", "Hashing", "Tries"]},
    "Algorithms":      {"icon": "🧮", "color": "#20BF6B", "subtopics": ["Sorting", "Searching", "Recursion", "Dynamic Programming", "Greedy Algorithms", "Backtracking", "Divide & Conquer", "Graph Algorithms", "Time & Space Complexity"]},
    "Database":        {"icon": "🗄️", "color": "#EB3B5A", "subtopics": ["SQL Basics", "Joins", "Indexes", "Normalization", "Transactions & ACID", "Stored Procedures", "NoSQL", "MongoDB"]},
    "Operating Systems":   {"icon": "💻", "color": "#778CA3", "subtopics": ["Processes & Threads", "Scheduling", "Memory Management", "Deadlocks", "File Systems", "Synchronization", "Virtual Memory"]},
    "Computer Networks":   {"icon": "🌐", "color": "#2BCBBA", "subtopics": ["OSI Model", "TCP/IP", "HTTP & HTTPS", "DNS", "Routing", "Sockets", "Network Security", "REST API"]},
    "System Design":   {"icon": "🏗️", "color": "#FF6584", "subtopics": ["Scalability", "Load Balancing", "Caching", "Database Design", "Microservices", "Message Queues", "CAP Theorem", "API Design"]},
    "Web Development": {"icon": "🌍", "color": "#F9CA24", "subtopics": ["HTML & CSS", "JavaScript", "React", "Node.js", "REST APIs", "Authentication", "Flask", "Django"]},
    "DevOps":          {"icon": "🔧", "color": "#6C5CE7", "subtopics": ["Git", "Docker", "Kubernetes", "CI/CD", "Linux Commands", "Cloud (AWS/GCP/Azure)", "Monitoring & Logging"]},
}

ASKED_STORE_FILE = os.path.join(os.path.dirname(__file__), "asked_questions.json")

def _load_asked():
    try:
        with open(ASKED_STORE_FILE, "r") as f:
            return json.load(f)
    except Exception as e:
        print(f"[_load_asked error] {e}")
        return {}

def _save_asked(store):
    try:
        with open(ASKED_STORE_FILE, "w") as f:
            json.dump(store, f)
    except:
        pass

_state = {
    "questions_cache": {},
    "asked_store": _load_asked()
}
_store_lock = threading.Lock()

# ── Thread-safe helpers (fix NameError: asked_questions_store) ────────────────
def _get_asked(key: str) -> list:
    """Thread-safe read of asked questions for a key."""
    with _store_lock:
        return list(_state["asked_store"].get(key, []))

def _set_asked(key: str, lst: list) -> None:
    """Thread-safe write + persist of asked questions for a key (capped at 100)."""
    with _store_lock:
        _state["asked_store"][key] = lst[-100:]
        _save_asked(_state["asked_store"])

FALLBACK_QUESTIONS = {
    "Lists": ["What is the difference between a list and a tuple in Python?", "How do you remove duplicates from a list?", "Explain list comprehension with an example.", "What is the difference between append() and extend()?", "How do you sort a list of dictionaries by a key?"],
    "Tuples": ["Why are tuples immutable in Python?", "When would you use a tuple instead of a list?", "How do you unpack a tuple?", "Can a tuple contain mutable objects?", "What is a named tuple?"],
    "Dictionaries": ["How does a Python dictionary work internally?", "What is the difference between get() and direct key access?", "How do you merge two dictionaries?", "Explain dictionary comprehension.", "What happens when you access a missing key?"],
    "OOP": ["What are the four pillars of OOP?", "Explain the difference between class and instance variables.", "What is method overriding?", "What is the difference between __str__ and __repr__?", "Explain multiple inheritance in Python."],
    "Functions": ["What is the difference between *args and **kwargs?", "Explain closures in Python.", "What is a lambda function?", "What is the difference between a function and a method?", "Explain recursion with an example."],
    "OOP Concepts": ["What is the difference between abstraction and encapsulation?", "Explain polymorphism with an example.", "What is an interface in Java?", "What is the difference between method overloading and overriding?", "Explain the SOLID principles."],
    "Collections": ["What is the difference between ArrayList and LinkedList?", "Explain HashMap internal working.", "What is the difference between HashSet and TreeSet?", "When would you use a Queue vs Stack?", "What is a ConcurrentHashMap?"],
    "Arrays": ["What is the time complexity of array access vs search?", "How do you find the second largest element in an array?", "Explain the sliding window technique.", "What is a dynamic array?", "How do you rotate an array?"],
    "Linked Lists": ["How do you detect a cycle in a linked list?", "How do you reverse a linked list?", "What is the difference between singly and doubly linked lists?", "How do you find the middle of a linked list?", "How do you merge two sorted linked lists?"],
    "Sorting": ["Explain quicksort and its time complexity.", "What is the difference between merge sort and quicksort?", "When would you use insertion sort?", "What is a stable sorting algorithm?", "Explain counting sort."],
    "SQL Basics": ["What is the difference between WHERE and HAVING?", "Explain the different types of JOINs.", "What is a primary key vs foreign key?", "What is normalization?", "Explain ACID properties."],
    "Pointers": ["What is a dangling pointer?", "What is the difference between a pointer and a reference?", "Explain pointer arithmetic.", "What is a null pointer?", "What is a void pointer?"],
    "Processes & Threads": ["What is the difference between a process and a thread?", "What is a deadlock and how do you prevent it?", "Explain context switching.", "What is a race condition?", "What is a semaphore?"],
    "OSI Model": ["Explain the 7 layers of the OSI model.", "What is the difference between TCP and UDP?", "What happens when you type a URL in a browser?", "What is DNS?", "What is the difference between HTTP and HTTPS?"],
}

FALLBACK_LOGICAL = [
    # Classic puzzles
    "If you have 8 balls and one is heavier, how do you find it in 2 weighings?",
    "A bat and ball cost $1.10. The bat costs $1 more than the ball. How much does the ball cost?",
    "How many times do clock hands overlap in a day?",
    "If 5 machines take 5 minutes to make 5 widgets, how long for 100 machines to make 100 widgets?",
    "You have two ropes that each burn in 1 hour. How do you measure 45 minutes?",
    "If you have a 3-litre and 5-litre jug, how do you measure exactly 4 litres?",
    "There are 3 boxes: one has apples, one has oranges, one has both. All labels are wrong. How do you fix them with one pick?",
    "How would you move Mount Fuji?",
    # Number sequences
    "What comes next in the sequence: 2, 6, 12, 20, 30, ?",
    "What comes next: 1, 1, 2, 3, 5, 8, 13, ?",
    "Find the odd one out: 121, 144, 169, 196, 200, 225.",
    "What comes next in the sequence: 3, 6, 11, 18, 27, ?",
    "What is the missing number: 2, 4, 8, 16, ?, 64?",
    "What comes next: 0, 3, 8, 15, 24, ?",
    "What is the next term: 1, 4, 9, 16, 25, ?",
    # Lateral thinking
    "A man walks into a restaurant and orders albatross soup. He goes home and kills himself. Why?",
    "A woman shoots her husband, then dines with him. How is this possible?",
    "A man lives on the 30th floor. Every morning he takes the elevator down to the ground floor. In the evening, he takes the elevator to the 15th floor and walks up the stairs. Why?",
    "How many piano tuners are there in Chicago? Walk through your estimation.",
    "You are in a dark room with a candle, a wood stove, and a gas lamp. You only have one match. What do you light first?",
    # Probability & math reasoning
    "If you flip a fair coin 3 times and get heads each time, what is the probability of getting heads on the 4th flip?",
    "How many golf balls fit in a school bus? Estimate step by step.",
    "In a group of 23 people, what is the probability that at least two share a birthday?",
    "You have a 50-card deck (no jokers, remove two suits). You draw one card. What is the probability it is a King?",
    "A train leaves City A at 60 mph. Another train leaves City B (300 miles away) at 40 mph toward City A. Where do they meet?",
    # Logical deduction
    "All Bloops are Razzies. All Razzies are Lazzies. Are all Bloops definitely Lazzies?",
    "You have three light switches outside a room. One controls the bulb inside. You can only enter the room once. How do you find which switch controls the bulb?",
    "There are five houses of different colours. The Englishman lives in the red house. The Swede has a dog. The Dane drinks tea. The green house is left of the white house. The green house owner drinks coffee. Who owns the fish?",
    "A snail is at the bottom of a 10-metre well. Each day it climbs 3 metres; each night it slips back 2 metres. How many days to escape?",
    "If a doctor gives you 3 pills and tells you to take one every half hour, how long do the pills last?",
    # Pattern & series
    "What is 40% of 50% of 200?",
    "If MANGO is coded as OCPIQ, how is GRAPE coded?",
    "A clock shows 3:15. What is the angle between the hour and minute hands?",
    "If you rearrange the letters CIFAIPC, you get the name of a famous: ocean, country, city, or animal?",
    "How many squares are on a standard 8x8 chessboard (count all sizes)?",
    # Estimation / Fermi
    "How many windows are in New York City?",
    "Estimate the number of petrol stations in India.",
    "How many seconds are in a year? Give a quick mental calculation.",
    "If you stacked all the pennies in the US on top of each other, how tall would the stack be?",
]

FALLBACK_BEHAVIOURAL = [
    # Conflict & teamwork
    "Tell me about a time you handled a conflict with a teammate.",
    "Describe a situation where you disagreed with your manager and how you resolved it.",
    "Tell me about a time you had to collaborate with someone who had a very different working style.",
    "Describe a situation where you had to work with a difficult person.",
    "Tell me about a time you had to build consensus among people with opposing views.",
    # Deadlines & pressure
    "Describe a situation where you had to meet a tight deadline.",
    "Tell me about a time you had to manage multiple high-priority tasks simultaneously.",
    "How do you prioritize tasks when everything seems urgent?",
    "Describe a time when you had to work under pressure and how you performed.",
    "Tell me about a project that failed and what you learned from it.",
    # Leadership & initiative
    "Give an example of when you showed leadership.",
    "Tell me about a time you took initiative without being asked.",
    "Describe a situation where you mentored or coached a colleague.",
    "Tell me about a time you motivated a team that was struggling.",
    "Give an example of a time you had to make a difficult decision quickly.",
    # Failure & growth
    "Tell me about a time you failed and what you learned.",
    "Describe a time you received critical feedback and how you handled it.",
    "Tell me about a time you made a mistake at work and how you fixed it.",
    "Describe a situation where you changed your mind because of someone else's perspective.",
    "Tell me about a skill you have actively worked to improve.",
    # Creativity & problem-solving
    "Give an example of a creative solution you came up with.",
    "Describe a situation where you had to solve a problem with limited resources.",
    "Tell me about a time you identified a process improvement that saved time or money.",
    "Describe a time you had to think outside the box to overcome an obstacle.",
    "Tell me about a project where you had to learn something completely new to succeed.",
    # Adaptation & change
    "Describe a time you had to adapt to a major change.",
    "Tell me about a time you had to quickly learn a new tool or technology.",
    "Describe a situation where your priorities suddenly shifted and how you managed it.",
    # Going above & beyond
    "Tell me about a time you went above and beyond for a project.",
    "Describe a situation where you took ownership of something outside your role.",
    "Tell me about a time your extra effort made a significant impact on the team or company.",
]


def _parse_questions(text, already_asked):
    """Parse numbered questions from AI output, deduplicating via normalised comparison."""
    import re
    # Build a normalised set so minor rephrasing is also blocked
    already_norms = {_normalize(q) for q in already_asked}
    seen_norms = set(already_norms)   # also dedup within this batch
    questions = []
    for l in text.splitlines():
        l = l.strip().replace("**", "").replace("*", "")
        if not l:
            continue
        if l.lower().startswith("ai interviewer:"):
            q = l.split(":", 1)[1].strip()
        else:
            match = re.match(r'^\d+[.)\s]+(.+)$', l)
            q = match.group(1).strip() if match else None
        if q and len(q) > 10:
            # Clean up the question string
            q = re.sub(r'^[-\d.)\s]+', '', q).strip()
            n = _normalize(q)
            if n not in seen_norms:
                seen_norms.add(n)
                questions.append(q)
    return questions


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def gemini_generate(prompt, temperature=0.9):
    global _key_index
    num_keys = len(API_KEYS)
    for attempt in range(num_keys * 3):
        try:
            client = get_client()
            result = client.models.generate_content(
                model="gemini-1.5-flash",
                contents=prompt,
                config=types.GenerateContentConfig(
                    temperature=temperature,
                )
            ).text
            return result
        except Exception as e:
            err = str(e)
            if "429" in err:
                import re
                _key_index += 1
                print(f"[429] Rotating to key {_key_index % num_keys}...")
                if attempt > 0 and attempt % num_keys == 0:
                    wait = 60
                    m = re.search(r'retryDelay.*?(\d+)s', err)
                    if m:
                        wait = int(m.group(1)) + 2
                    print(f"All keys exhausted. Waiting {wait}s...")
                    time.sleep(wait)
                else:
                    time.sleep(0.5)
            else:
                print(f"[gemini_generate error] {e}")
                raise
    raise Exception("All API keys exhausted")


def db_get_questions(key, count=10):
    """Retrieve `count` fresh questions from the DB cache for `key`."""
    try:
        db = get_db()
        row = db.execute("SELECT questions FROM question_cache WHERE key=?", (key,)).fetchone()
        db.close()
        if row:
            all_q = json.loads(row["questions"])
            all_q = [q for q in all_q if not q.startswith(("Explain ", "Sample "))]
            if not all_q:
                return None
            already_shown = _get_asked(key)
            # Normalised comparison so rephrased duplicates are also caught
            already_norms = {_normalize(q) for q in already_shown}
            fresh = [q for q in all_q if _normalize(q) not in already_norms]
            if not fresh:
                # Partial rotation: drop the oldest half instead of a full reset
                # so we never immediately replay the exact same set.
                half = max(1, len(already_shown) // 2)
                trimmed = already_shown[half:]
                _set_asked(key, trimmed)
                trimmed_norms = {_normalize(q) for q in trimmed}
                fresh = [q for q in all_q if _normalize(q) not in trimmed_norms]
                if not fresh:
                    fresh = all_q
            if len(all_q) < max(15, count * 2):
                threading.Thread(target=lambda: _refresh_cache(key)).start()
            random.shuffle(fresh)
            chosen = fresh[:count]
            _set_asked(key, already_shown + chosen)
            return chosen
    except Exception as e:
        print(f"[db_get_questions error] {e}")
        pass
    return None

def build_prompt(subject, subtopic, mode, count, avoid_str):
    if mode == "technical":
        style = ("Use varied styles: 'How does...', 'Why is...', 'What happens if...', "
                 "'Give a scenario where...'. Mix concept, scenario, and problem-solving questions.")
    elif mode == "behavioural":
        style = ("Use HR scenario formats: 'Tell me about a time...', 'How would you handle...', "
                 "'Describe a situation where...'. Focus on real workplace situations.")
    else:  # logical
        style = ("Generate short logic puzzles, number series, pattern recognition, "
                 "or reasoning questions. Keep each question under 2 sentences.")

    avoid = (f"\nCRITICAL: Do NOT repeat, rephrase, or closely paraphrase ANY of these questions: {avoid_str}"
             f"\nEvery question MUST be meaningfully different from all the above.") if avoid_str else ""
    return (
        f"Generate exactly {count} unique {mode} interview questions "
        f"about '{subtopic}' in {subject}. "
        f"{style}{avoid} "
        f"Output ONLY a numbered list 1 to {count}. No explanations, no answers, no headers. "
        f"Ensure every question is distinct and high-quality."
    )

def _refresh_cache(key):
    parts = key.split("|")
    if len(parts) != 2 or key.startswith("_special_"):
        return
    subject, subtopic = parts
    already = _get_asked(key)                        # ← thread-safe
    avoid = ("Do NOT repeat: " + " | ".join(already[-20:])) if already else ""
    prompt = build_prompt(subject, subtopic, "technical", 15, avoid)
    try:
        text = gemini_generate(prompt, 0.9).strip()
        new_q = _parse_questions(text, already)
        if new_q:
            db_save_questions(key, new_q)
            _set_asked(key, already + new_q)         # ← thread-safe
    except Exception as e:
        print(f"[refresh_cache error] {e}")

def db_save_questions(key, questions):
    try:
        with _db_lock:
            db = get_db()
            row = db.execute("SELECT questions FROM question_cache WHERE key=?", (key,)).fetchone()
            existing = json.loads(row["questions"]) if row else []
            merged = list({q: None for q in existing + questions}.keys())[:30]
            db.execute("INSERT OR REPLACE INTO question_cache (key, questions) VALUES (?,?)",
                       (key, json.dumps(merged)))
            db.commit()
            db.close()
    except:
        pass


def generate_questions(subject, subtopic):
    key = f"{subject}|{subtopic}"
    cached = db_get_questions(key, count=10)
    if cached:
        print(f"[DB cache hit] {key} -> {len(cached)} questions")
        return cached

    already_asked = _get_asked(key)
    bank_questions = list(HARDCODED_QUESTIONS.get(key, []) + list(FALLBACK_QUESTIONS.get(subtopic, [])))
    # Include ALL previously asked + the full bank so nothing is repeated
    all_avoid = list(dict.fromkeys(already_asked + bank_questions))
    avoid_str = " | ".join(all_avoid[-60:]) if all_avoid else ""
    # Ask for 15 questions to ensure we get at least 10 after deduplication
    prompt = build_prompt(subject, subtopic, "technical", 15, avoid_str)

    # ── Groq → Qwen → Gemini → Hardcoded (4-tier pipeline) ───────────────────
    for generator, label in [
        (groq_generate, "Groq (primary)"),
        (qwen_generate, "Qwen via Cerebras (fallback)"),
        (gemini_generate, "Gemini (final-AI)"),
    ]:
        try:
            print(f"[generate_questions] Trying {label}...")
            text = generator(prompt).strip()
            print(f"[{label} response]\n{text}\n")
            questions = _parse_questions(text, all_avoid)
            if len(questions) >= 10:
                scored = _score_and_filter(questions, all_avoid)
                _set_asked(key, already_asked + scored)
                db_save_questions(key, scored)
                print(f"[generate_questions] {label} -> {len(scored)} scored questions")
                return scored[:10]
            print(f"[generate_questions] {label} only parsed {len(questions)} (needed 10) -- falling back")
        except Exception as e:
            print(f"[generate_questions] {label} FAILED: {str(e)[:120]} -- trying next")

    print("[generate_questions] All generators failed -- using hardcoded bank")
    fallback = HARDCODED_QUESTIONS.get(key) or FALLBACK_QUESTIONS.get(subtopic, [])
    if fallback:
        already = _get_asked(key)
        already_norms = {_normalize(q) for q in already}
        fresh = [q for q in fallback if _normalize(q) not in already_norms]
        if not fresh:
            # Partial rotation instead of full reset
            half = max(1, len(already) // 2)
            _set_asked(key, already[half:])
            already_norms = {_normalize(q) for q in already[half:]}
            fresh = [q for q in fallback if _normalize(q) not in already_norms]
            if not fresh:
                fresh = list(fallback)
        random.shuffle(fresh)
        chosen = fresh[:10]
        _set_asked(key, _get_asked(key) + chosen)
        return chosen
    return [f"Explain {subtopic} concept {i+1}." for i in range(10)]


def _generate_special(mode):
    key = f"_special_{mode}"
    cached = db_get_questions(key, count=10)
    if cached:
        print(f"[DB cache hit] {key} -> {len(cached)} questions")
        return cached

    already_asked = _get_asked(key)
    # Send up to 60 previously asked questions to maximise avoidance
    avoid_str = " | ".join(already_asked[-60:]) if already_asked else ""
    subject = "Logical Reasoning" if mode == "logical" else "Behavioural and HR"
    prompt = build_prompt(subject, "General", mode, 15, avoid_str)

    # ── Groq → Qwen → Gemini → Hardcoded (4-tier pipeline) ───────────────────
    for generator, label in [
        (groq_generate, "Groq (primary)"),
        (qwen_generate, "Qwen via Cerebras (fallback)"),
        (gemini_generate, "Gemini (final-AI)"),
    ]:
        try:
            print(f"[_generate_special] Trying {label} for '{mode}'...")
            raw = generator(prompt).strip()
            print(f"[{label} response]\n{raw}\n")
            questions = _parse_questions(raw, already_asked)
            print(f"[_generate_special] {label} parsed {len(questions)} questions")
            if len(questions) >= 10:
                scored = _score_and_filter(questions, already_asked)
                _set_asked(key, already_asked + scored)
                db_save_questions(key, scored)
                return scored[:10]
            print(f"[_generate_special] {label} only {len(questions)} questions (needed 10) -- falling back")
        except Exception as e:
            print(f"[_generate_special] {label} FAILED: {str(e)[:120]} -- trying next")

    print(f"[_generate_special] All generators failed for '{mode}' -- using static fallback bank")
    fallback = FALLBACK_LOGICAL if mode == "logical" else FALLBACK_BEHAVIOURAL
    already = _get_asked(key)
    already_norms = {_normalize(a) for a in already}
    fresh = [q for q in fallback if _normalize(q) not in already_norms]
    if not fresh:
        # Partial rotation instead of full reset
        half = max(1, len(already) // 2)
        _set_asked(key, already[half:])
        already_norms = {_normalize(a) for a in already[half:]}
        fresh = [q for q in fallback if _normalize(q) not in already_norms]
        if not fresh:
            fresh = list(fallback)
    random.shuffle(fresh)
    chosen = fresh[:10]
    _set_asked(key, _get_asked(key) + chosen)
    return chosen


def _prefetch(subject, subtopic):
    qc = _state["questions_cache"]
    key = f"{subject}|{subtopic}"
    if key not in qc:
        try:
            qs = generate_questions(subject, subtopic)
            qc[key] = qs
            print(f"[prefetch] {key} → {len(qs)} questions ready")
        except Exception as e:
            print(f"[prefetch error] {e}")
            qc[key] = [
                f"How does {subtopic} work in {subject}?",
                f"Why is {subtopic} important in {subject}?",
                f"Give a scenario where {subtopic} is used in {subject}.",
                f"What happens if {subtopic} is misused in {subject}?",
                f"How would you debug a {subtopic} issue in {subject}?",
                f"Explain the best practices for {subtopic} in {subject}.",
                f"What are the common pitfalls of {subtopic}?",
                f"How has {subtopic} evolved in recent {subject} versions?",
                f"Compare {subtopic} with alternative approaches in {subject}.",
                f"Describe a complex architecture using {subtopic}."
            ]


def prefetch_questions(subject, subtopics):
    pass  # Disabled to avoid rate limiting


def is_gibberish(answer):
    words = answer.strip().split()
    if not words: return True
    real = [w for w in words if w.isalpha() and len(w) >= 3]
    if not real: return True
    meaningful = [w for w in real if any(c in "aeiouAEIOU" for c in w)]
    return len(meaningful) / len(real) < 0.5


def _normalize(q: str) -> str:
    import re
    return re.sub(r'[^a-z0-9 ]', '', q.lower().strip())

def _score_and_filter(questions: list, already_asked: list) -> list:
    seen_norm = {_normalize(q) for q in already_asked}
    deduped = []
    for q in questions:
        n = _normalize(q)
        if n not in seen_norm:
            seen_norm.add(n)
            deduped.append(q)
    return deduped if deduped else questions


def _parse_score_feedback(text):
    score, feedback = 5, ""
    for line in text.strip().splitlines():
        line = line.strip()
        if line.startswith("SCORE:"):
            try: score = max(0, min(10, int(line.split(":",1)[1].strip())))
            except: pass
        elif line.startswith("FEEDBACK:"):
            feedback = line.split(":",1)[1].strip()
    return score, feedback


def score_answer(question, answer):
    if not answer.strip() or is_gibberish(answer):
        return 0, "Answer is gibberish or irrelevant."
    prompt = (
        f"You are a strict technical interview evaluator.\n"
        f"Question: {question}\nAnswer: {answer}\n\n"
        f"Reply in EXACTLY this format, nothing else:\nSCORE: <number 0-10>\nFEEDBACK: <one sentence>"
    )
    # Gemini → Qwen (Cerebras) → keyword fallback
    try:
        return _parse_score_feedback(gemini_generate(prompt))
    except:
        pass
    try:
        return _parse_score_feedback(qwen_generate(prompt))
    except:
        pass
    keywords = [w.lower() for w in question.split() if len(w) > 4]
    matched  = sum(1 for k in keywords if k in answer.lower())
    
    # Heuristic scoring based on length and keywords
    if len(answer.split()) < 5:
        score = min(2, matched)
    else:
        ratio = matched / len(keywords) if keywords else 0.5
        score = max(2, min(10, round(ratio * 10 + (len(answer.split()) / 50 * 2))))
    
    feedback = "Good answer!" if score >= 7 else "Decent attempt." if score >= 4 else "Needs improvement. Try to be more detailed."
    return score, feedback


def get_summary(answered, total, avg):
    if avg >= 8:   grade = "Outstanding! 🏆"
    elif avg >= 6: grade = "Good job! 👍"
    elif avg >= 4: grade = "Decent effort! 📈"
    else:          grade = "Keep practicing! 💪"
    return f"You scored {avg:.1f}/10 on average across {answered}/{total} questions. {grade}"


def save_history(subject, subtopic, mode, score, max_score, pct, grade, answered, total):
    if "user_id" in session:
        with _db_lock:
            db = get_db()
            db.execute(
                "INSERT INTO history (user_id,subject,subtopic,mode,score,max_score,pct,grade,answered,total) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (session["user_id"], subject, subtopic, mode, score, max_score, pct, grade, answered, total)
            )
            db.commit()
            db.close()


# ── Auth Routes ───────────────────────────────────────────────────────────────

@app.route("/")
def index():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return render_template("index.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        db = get_db()
        user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        db.close()
        if user and user["password"] == password:
            session["user_id"]  = user["id"]
            session["username"] = user["username"]
            return redirect(url_for("dashboard"))
        return render_template("login.html", error="Invalid username or password.")
    return render_template("login.html", error=None)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        if len(username) < 4:
            return render_template("register.html", error="Username must be at least 4 characters.")
        password = username[:4]
        db = get_db()
        try:
            db.execute("INSERT INTO users (username, password) VALUES (?,?)", (username, password))
            db.commit()
            user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            session["user_id"]  = user["id"]
            session["username"] = user["username"]
            db.close()
            return redirect(url_for("dashboard"))
        except Exception as e:
            print(f"[register error] {e}")
            db.close()
            return render_template("register.html", error="Registration failed. Username might already exist.")
    return render_template("register.html", error=None)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/dashboard")
@login_required
def dashboard():
    db = get_db()
    history = db.execute(
        "SELECT * FROM history WHERE user_id=? ORDER BY created DESC",
        (session["user_id"],)
    ).fetchall()
    db.close()
    return render_template("dashboard.html", username=session["username"], history=history)


# ── Main Routes ───────────────────────────────────────────────────────────────

@app.route("/categories")
@login_required
def categories():
    return render_template("categories.html")


@app.route("/home")
@login_required
def home():
    return render_template("home.html", topics=TOPICS)


@app.route("/subtopics/<subject>")
@login_required
def subtopics(subject):
    t = TOPICS.get(subject)
    if not t:
        return redirect(url_for("home"))
    prefetch_questions(subject, t["subtopics"])
    return render_template("subtopics.html", subject=subject, topic=t)


@app.route("/logical")
@login_required
def logical():
    uid, uname = session.get("user_id"), session.get("username")
    session.clear()
    session.update({"user_id": uid, "username": uname, "mode": "logical",
                    "q_index": 0, "answers": [], "score": 0,
                    "subject": "Logical", "subtopic": "Reasoning",
                    "questions": _generate_special("logical")})
    return redirect(url_for("interview"))


@app.route("/behavioural")
@login_required
def behavioural():
    print("[behavioural route called]")
    uid, uname = session.get("user_id"), session.get("username")
    session.clear()
    print("[behavioural] calling _generate_special...")
    questions = _generate_special("behavioural")
    print(f"[behavioural] got {len(questions)} questions: {questions[:2]}")
    session.update({"user_id": uid, "username": uname, "mode": "behavioural",
                    "q_index": 0, "answers": [], "score": 0,
                    "subject": "Behavioural", "subtopic": "HR Questions",
                    "questions": questions})
    return redirect(url_for("interview"))


@app.route("/start/<subject>/<subtopic>")
@login_required
def start(subject, subtopic):
    uid, uname = session.get("user_id"), session.get("username")
    session.clear()
    session.update({"user_id": uid, "username": uname,
                    "subject": subject, "subtopic": subtopic,
                    "q_index": 0, "answers": [], "score": 0})
    cache_key = f"{subject}|{subtopic}"
    if cache_key in _state["questions_cache"]:
        session["questions"] = _state["questions_cache"].pop(cache_key)
        return redirect(url_for("interview"))
    session["ready"] = False
    threading.Thread(target=lambda: _prefetch(subject, subtopic)).start()
    return render_template("loading.html", subtopic=subtopic)


@app.route("/check_ready")
def check_ready():
    cache_key = f"{session.get('subject','')}|{session.get('subtopic','')}"
    if cache_key in _state["questions_cache"]:
        session["questions"] = _state["questions_cache"].pop(cache_key)
        session.modified = True
        return jsonify({"ready": True})
    return jsonify({"ready": False})


@app.route("/interview", methods=["GET", "POST"])
@login_required
def interview():
    if "questions" not in session:
        return redirect(url_for("categories"))

    qs       = session["questions"]
    idx      = session["q_index"]
    total    = len(qs)
    subject  = session["subject"]
    subtopic = session["subtopic"]
    color    = TOPICS.get(subject, {}).get("color", "#6C63FF")
    icon     = TOPICS.get(subject, {}).get("icon", "🤖")

    if request.method == "POST":
        action = request.form.get("action")
        answer = request.form.get("answer", "").strip()
        if action == "skip":
            session["answers"] = session.get("answers", []) + [{
                "question": qs[idx], "answer": "(Skipped)",
                "score": 0, "words": 0, "feedback": "You skipped this question."
            }]
        else:
            score, feedback = score_answer(qs[idx], answer)
            session["score"] = session.get("score", 0) + score
            session["answers"] = session.get("answers", []) + [{
                "question": qs[idx], "answer": answer,
                "score": score, "words": len(answer.split()), "feedback": feedback
            }]
        session["q_index"] = idx + 1
        if session["q_index"] >= total:
            return redirect(url_for("results"))
        return redirect(url_for("interview"))

    return render_template("interview.html",
        ai_question=qs[idx], q_index=idx, total=total,
        subject=subject, subtopic=subtopic, color=color, icon=icon)


@app.route("/results")
@login_required
def results():
    if "answers" not in session:
        return redirect(url_for("categories"))

    answers   = session["answers"]
    total     = len(answers)
    score     = session.get("score", 0)
    max_score = total * 10
    pct       = int((score / max_score) * 100) if max_score else 0
    answered  = sum(1 for a in answers if a["answer"] != "(Skipped)")
    avg       = score / answered if answered else 0
    subject   = session["subject"]
    subtopic  = session["subtopic"]
    color     = TOPICS.get(subject, {}).get("color", "#6C63FF")
    icon      = TOPICS.get(subject, {}).get("icon", "🤖")

    if pct >= 90:   grade, gc = "Excellent 🏆", "#20BF6B"
    elif pct >= 75: grade, gc = "Good 👍",       "#6C63FF"
    elif pct >= 50: grade, gc = "Average 📈",    "#F7B731"
    else:           grade, gc = "Needs Improvement 💪", "#FF6584"

    save_history(subject, subtopic, session.get("mode","technical"), score, max_score, pct, grade, answered, total)

    return render_template("results.html",
        answers=answers, score=score, max_score=max_score,
        pct=pct, grade=grade, grade_color=gc,
        summary=get_summary(answered, total, avg),
        subject=subject, subtopic=subtopic, color=color,
        icon=icon, answered=answered, total=total)


if __name__ == "__main__":
    print("\n" + "="*50)
    print("🚀 INTERVIEW AI v2.0 - PREMIUM ENGINE STARTING")
    print("="*50 + "\n")
    threading.Timer(1, lambda: webbrowser.open("http://127.0.0.1:5000")).start()
    app.run(debug=True, port=5000, extra_files=[], use_reloader=True, reloader_type="stat", exclude_patterns=["*.pyc", os.path.join(os.path.dirname(os.__file__), "*")])



#!/usr/bin/env python3
"""
Bot de veille bons plans -> Telegram.

Critères :
  - remise >= 50 %  OU  2e produit offert / remisé  OU  cagnotte fidélité >= 40 %
  - niches : jouets, beauté/hygiène, petit électroménager, cuisine, puériculture,
    vêtements, chaussures, entretien maison, fournitures scolaires...
  - exclut l'alimentaire et les offres en langue étrangère / dématérialisées

Installation :  pip install feedparser requests
Config      :  export TELEGRAM_TOKEN="123:ABC..."   (créé via @BotFather)
               export TELEGRAM_CHAT_ID="123456789"   (via @userinfobot)
Lancement   :  python bot_bons_plans.py            (boucle toutes les 10 min)
               python bot_bons_plans.py --once     (une passe, pour cron)
               python bot_bons_plans.py --dry      (affiche sans envoyer)
"""
import html
import json
import os
import re
import sys
import time
from pathlib import Path

import feedparser
import requests

# ---------------------------------------------------------------- CONFIG ----
FEEDS = [
    "https://www.dealabs.com/rss/nouveaux",
    "https://www.dealabs.com/rss/hot",
    # Ajoute ici d'autres flux RSS de sites français si tu en as.
]
INTERVAL_SECONDS = 600
SEEN_FILE = Path(__file__).with_name("seen.json")

MIN_PERCENT = 50      # remise minimum
MIN_CASHBACK = 40     # cagnotte fidélité minimum (%)

# Mots-clés des catégories voulues (si aucun n'est présent, l'offre est ignorée)
CATEGORIES = {
    "jouets": ["jouet", "lego", "playmobil", "poupée", "peluche", "puzzle", "jeu de société",
               "barbie", "hot wheels", "nerf", "fisher-price", "vtech", "smoby", "mattel",
               "playmais", "schleich", "ravensburger", "kapla", "clementoni", "megablocks"],
    "beauté/hygiène": ["parfum", "shampoing", "shampooing", "crème", "maquillage", "rasoir",
                       "brosse à dents", "oral-b", "gillette", "l'oréal", "garnier", "nivea",
                       "maybelline", "nuxe", "vichy", "dentifrice", "déodorant", "soin",
                       "mascara", "vernis", "sèche-cheveux", "lisseur", "epilateur", "épilateur"],
    "petit électroménager": ["aspirateur", "robot", "cafetière", "bouilloire", "grille-pain",
                             "friteuse", "airfryer", "air fryer", "mixeur", "blender", "fer à repasser",
                             "centrale vapeur", "senseo", "nespresso", "dolce gusto", "tefal",
                             "moulinex", "seb", "rowenta", "krups", "philips", "russell hobbs",
                             "magimix", "kitchenaid", "ninja", "cookeo", "multicuiseur"],
    "cuisine": ["poêle", "casserole", "cocotte", "couteau", "ustensile", "vaisselle", "assiette",
                "verre", "tupperware", "lock&lock", "le creuset", "staub", "wmf", "zwilling",
                "batterie de cuisine", "moule", "cuisine"],
    "puériculture": ["bébé", "puériculture", "poussette", "siège auto", "couche", "pampers",
                     "babymoov", "chicco", "bébé confort", "cybex", "maxi-cosi", "biberon",
                     "tétine", "lingette", "écoute-bébé", "transat", "park"],
    "vêtements": ["t-shirt", "tee-shirt", "pull", "jean", "veste", "manteau", "robe", "pantalon",
                  "sweat", "doudoune", "chemise", "legging", "pyjama", "sous-vêtement", "chaussette",
                  "kiabi", "h&m", "zara", "celio", "jules", "okaïdi", "vêtement", "levi's",
                  "tommy hilfiger", "lacoste", "ralph lauren", "petit bateau", "jogging"],
    "chaussures": ["chaussure", "basket", "sneaker", "botte", "sandale", "mocassin", "pantoufle",
                   "nike", "adidas", "puma", "new balance", "reebok", "converse", "vans",
                   "skechers", "asics", "timberland", "birkenstock", "crocs", "salomon"],
    "entretien maison": ["lessive", "adoucissant", "nettoyant", "détergent", "éponge", "balai",
                         "serpillière", "essuie-tout", "papier toilette", "sacs poubelle",
                         "javel", "ariel", "skip", "persil", "dash", "mir", "paic", "cif",
                         "sanytol", "dosettes lave-vaisselle", "finish", "vanish", "le chat",
                         "entretien"],
    "fournitures scolaires": ["cahier", "stylo", "crayon", "trousse", "cartable", "sac à dos",
                              "classeur", "feutre", "surligneur", "calculatrice", "bic", "stabilo",
                              "clairefontaine", "oxford", "fournitures", "scolaire", "agenda",
                              "compas", "colle", "gomme", "papeterie"],
}

# Alimentaire / boissons -> exclu
FOOD_EXCLUDE = [
    "alimentaire", "boisson", "bière", "biere", "vin ", "champagne", "whisky", "rhum", "vodka",
    "café en grains", "café moulu", "capsules de café", "thé ", "chocolat", "bonbon", "biscuit",
    "céréales", "pâtes", "riz ", "conserve", "huile d'olive", "fromage", "viande", "poisson",
    "surgelé", "pizza", "yaourt", "lait ", "jus de", "soda", "coca", "snack", "chips", "épicerie",
    "pâtisserie", "boulangerie", "burger", "kebab", "restaurant", "uber eats", "deliveroo",
    "too good to go", "fruits", "légumes", "croquettes",
]

# Hors périmètre : jeux vidéo/dématérialisé, sites non français
FOREIGN_OR_DIGITAL_EXCLUDE = [
    "steam", "epic games", "gog.com", "humble", "origin", "ubisoft connect", "eshop", "psn",
    "playstation store", "xbox store", "game pass", "clé cd", "dématérialisé", "dlc", "ps5", "ps4",
    "switch jeu", "aliexpress", "temu", "shein", "amazon.com", "amazon.de", "amazon.it",
    "amazon.es", "amazon.co.uk", ".co.uk", ".de/", "ebay.com", "walmart", "target.com",
    "in english", "disponible en anglais", "audio anglais",
]

# Mots courants anglais : si le titre en contient trop, on le considère étranger
EN_STOPWORDS = {"the", "and", "with", "for", "free", "off", "get", "your", "from", "sale",
                "deal", "buy", "save", "shipping", "only"}

# ----------------------------------------------------------------- LOGIQUE ---
PCT = re.compile(r"-\s?(\d{2,3})\s?%")
UP_TO = re.compile(r"jusqu['’]?\s?à\s*-?\s?\d{2,3}\s?%", re.I)
SECOND = re.compile(
    r"(\b2\s?(e|è?me|nd)\b|\bdeuxi[èe]me\b|\bsecond\b)[^.]{0,30}(offert|gratuit|-\s?\d{2,3}\s?%)"
    r"|\b(\d)\s?achet[ée]s?\s?[,:=]?\s?(\d)\s?offert"
    r"|\b(1|un)\s?achet[ée]\s?[,:=]?\s?(1|un)\s?offert"
    r"|\b2\s?pour\s?1\b",
    re.I,
)
CASHBACK = re.compile(
    r"(\d{2,3})\s?%[^.]{0,40}(cagnott|fid[ée]lit)|(cagnott|fid[ée]lit)[^.]{0,40}?(\d{2,3})\s?%",
    re.I,
)


def clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def detect_offer(text: str):
    """Retourne une description du type de remise trouvée, ou None."""
    t = UP_TO.sub(" ", text)  # ignore les « jusqu'à -70 % » trop vagues

    pcts = [int(p) for p in PCT.findall(t)]
    best = max(pcts) if pcts else 0

    cb_vals = [int(g) for m in CASHBACK.finditer(t) for g in m.groups() if g and g.isdigit()]
    cashback = max(cb_vals) if cb_vals else 0

    reasons = []
    if best >= MIN_PERCENT:
        reasons.append(f"-{best} %")
    if SECOND.search(t):
        reasons.append("remise sur le 2e article")
    if cashback >= MIN_CASHBACK:
        reasons.append(f"{cashback} % en cagnotte fidélité")
    return " + ".join(reasons) or None


def detect_category(text: str):
    low = text.lower()
    for cat, words in CATEGORIES.items():
        if any(w in low for w in words):
            return cat
    return None


def is_excluded(text: str) -> bool:
    low = f" {text.lower()} "
    if any(w in low for w in FOOD_EXCLUDE):
        return True
    if any(w in low for w in FOREIGN_OR_DIGITAL_EXCLUDE):
        return True
    words = re.findall(r"[a-z']+", low)
    if sum(w in EN_STOPWORDS for w in words) >= 3:
        return True
    return False


def load_seen() -> set:
    try:
        return set(json.loads(SEEN_FILE.read_text()))
    except Exception:
        return set()


def save_seen(seen: set) -> None:
    SEEN_FILE.write_text(json.dumps(sorted(seen)[-5000:]))


def send_telegram(msg: str, dry: bool) -> None:
    if dry:
        print(msg, "\n" + "-" * 40)
        return
    token = os.environ["TELEGRAM_TOKEN"]
    chat = os.environ["TELEGRAM_CHAT_ID"]
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data={"chat_id": chat, "text": msg, "parse_mode": "HTML",
              "disable_web_page_preview": False},
        timeout=20,
    )
    if not r.ok:
        print("Erreur Telegram :", r.text)


def run_once(dry: bool = False) -> None:
    seen = load_seen()
    found = 0
    for url in FEEDS:
        feed = feedparser.parse(url)
        for e in feed.entries:
            uid = e.get("id") or e.get("link")
            if not uid or uid in seen:
                continue
            seen.add(uid)

            title = clean(e.get("title", ""))
            body = clean(e.get("summary", ""))
            text = f"{title} {body}"

            if is_excluded(text):
                continue
            offer = detect_offer(text)
            cat = detect_category(text)
            if not offer or not cat:
                continue

            found += 1
            msg = (f"🔥 <b>{html.escape(title)}</b>\n"
                   f"🏷️ {html.escape(offer)}  •  📦 {cat}\n"
                   f"{e.get('link', '')}")
            send_telegram(msg, dry)
    save_seen(seen)
    print(f"[{time.strftime('%H:%M:%S')}] {found} offre(s) envoyée(s).")


if __name__ == "__main__":
    dry = "--dry" in sys.argv
    if "--once" in sys.argv or dry:
        run_once(dry)
    else:
        while True:
            try:
                run_once()
            except Exception as exc:  # on ne plante pas la boucle
                print("Erreur :", exc)
            time.sleep(INTERVAL_SECONDS)

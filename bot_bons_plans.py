#!/usr/bin/env python3
"""
Bot de veille bons plans (v2) -> Telegram.

Garde une offre si :
  - remise >= 50 % (annoncée OU calculée depuis « au lieu de X € »)
  - OU remise sur le 2e article (2e offert, 2e à -50 %, 1 acheté = 1 offert...)
  - OU cagnotte fidélité >= 40 %
Exclut : alimentaire, jeux dématérialisés, sites/offres étrangers, abonnements/voyages.

Variables d'environnement : TELEGRAM_TOKEN, TELEGRAM_CHAT_ID
Options : --once (une passe, pour GitHub Actions / cron)  --dry (affiche sans envoyer)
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

# ================================================================ RÉGLAGES ==
FEEDS = [
    "https://www.dealabs.com/rss/nouveaux",
    "https://www.dealabs.com/rss/hot",
    # Autres sources (sites éditoriaux de bons plans, surtout high-tech / électroménager)
    "https://www.lesnumeriques.com/rss-gooddeals.xml",
]

# Pages « enseigne » de Dealabs : chaque enseigne a son propre flux, ce qui évite de
# rater ses offres noyées dans le flux général. Un flux qui n'existe pas est simplement
# ignoré (il apparaît dans les logs GitHub : « Flux vide ou inaccessible »).
MERCHANT_GROUPS = [
    "carrefour", "auchan", "cdiscount", "leclerc", "intermarche", "monoprix", "lidl", "action",
    "kiabi", "fnac", "darty", "boulanger", "ikea", "leroy-merlin", "la-redoute", "decathlon",
    "zalando", "king-jouet", "la-grande-recre", "orchestra", "sephora", "yves-rocher", "amazon",
    "cora", "but", "conforama", "maisons-du-monde", "jeux-jouets", "puericulture",
    "joueclub", "joue-club", "gifi", "carrefour-market", "auchan-drive",
]
FEEDS += [f"https://www.dealabs.com/rss/groupe/{g}" for g in MERCHANT_GROUPS]

# Tu peux aussi ajouter d'autres flux RSS sans toucher au code, via un secret GitHub
# EXTRA_FEEDS (adresses séparées par des virgules).
FEEDS += [u.strip() for u in os.environ.get("EXTRA_FEEDS", "").split(",") if u.strip()]
INTERVAL_SECONDS = 600          # seulement pour le mode boucle (hors --once)
SEEN_FILE = Path(__file__).with_name("seen.json")

MIN_PERCENT = 50                # remise minimum (%)
MIN_CASHBACK = 40               # cagnotte fidélité minimum (%)
MAX_PER_RUN = 15                # max de messages par passage (anti-spam)

# --- Enseignes prioritaires : seuil de remise plus bas + marqueur ⭐ dans le message ---
PRIORITY_MERCHANTS = ["carrefour", "auchan", "joueclub", "jouéclub", "joué club", "joue club"]
PRIORITY_MIN_PERCENT = 30

# --- Mode achat-revente (Amazon, FBM) --------------------------------------------
# Estimation GROSSIÈRE. Prix de revente supposé = prix habituel de l'offre x RESALE_FACTOR
# (ou, à défaut, prix déduit de la remise annoncée). À toujours vérifier sur Amazon / Keepa.
RESALE_MODE = True
RESALE_FACTOR = 0.90            # revente = prix de référence x 0,90
AMAZON_FEE_RATE = 0.15          # commission Amazon
TAX_RATE = 0.10                 # charges sociales et fiscales, calculées sur le prix de vente
PACKAGING_COST = 2.0            # emballage par article (€)
SHIPPING_COST = 8.5             # frais d'envoi moyens par article (€)
FIXED_COSTS = PACKAGING_COST + SHIPPING_COST
MIN_PROFIT = 5.0                # profit net estimé minimum (€)
MIN_ROI = 25                    # retour sur investissement minimum (%)
MIN_BUY_PRICE = 5.0             # prix d'achat minimum (€)
MAX_BUY_PRICE = 100.0           # prix d'achat maximum (€)
# True = en mode revente, une offre dont le prix n'a pas pu être lu est écartée
# (sinon elle passerait sur la seule base de la remise, sans calcul de marge).
REQUIRE_PRICES = True

# Produits de marque : True = n'envoie que les offres où une marque connue (liste BRANDS)
# apparaît ; False = envoie tout, en marquant 🔖 quand une marque connue est détectée.
REQUIRE_KNOWN_BRAND = False

# True  = uniquement tes catégories listées ci-dessous
# False = tout ce qui n'est pas alimentaire (catégorie « autre » incluse)
ONLY_LISTED_CATEGORIES = False

CATEGORIES = {
    "🧸 jouets": ["jouet", "lego", "playmobil", "poupée", "peluche", "puzzle", "jeu de société",
                  "barbie", "hot wheels", "nerf", "fisher-price", "vtech", "smoby", "mattel",
                  "schleich", "ravensburger", "clementoni", "mega bloks", "dobble", "monopoly"],
    "💄 beauté/hygiène": ["parfum", "eau de toilette", "shampoing", "shampooing", "crème", "maquillage",
                          "rasoir", "brosse à dents", "oral-b", "gillette", "l'oréal", "garnier",
                          "nivea", "maybelline", "nuxe", "vichy", "dentifrice", "déodorant", "soin",
                          "mascara", "vernis", "sèche-cheveux", "lisseur", "épilateur", "epilateur",
                          "sérum", "gel douche", "savon"],
    "🔌 petit électroménager": ["aspirateur", "robot", "cafetière", "bouilloire", "grille-pain",
                                "friteuse", "airfryer", "air fryer", "mixeur", "blender", "fer à repasser",
                                "centrale vapeur", "senseo", "nespresso", "dolce gusto", "tefal",
                                "moulinex", "rowenta", "krups", "russell hobbs", "magimix",
                                "kitchenaid", "ninja", "cookeo", "multicuiseur", "dyson"],
    "🍳 cuisine": ["poêle", "casserole", "cocotte", "couteau", "ustensile", "vaisselle", "assiette",
                   "tupperware", "lock&lock", "le creuset", "staub", "wmf", "zwilling",
                   "batterie de cuisine", "moule", "autocuiseur", "set de cuisine"],
    "👶 puériculture": ["bébé", "puériculture", "poussette", "siège auto", "couche", "pampers",
                        "babymoov", "chicco", "bébé confort", "cybex", "maxi-cosi", "biberon",
                        "tétine", "lingette", "écoute-bébé", "transat", "parc bébé", "lit bébé"],
    "👕 vêtements": ["t-shirt", "tee-shirt", "pull", "jean", "veste", "manteau", "robe", "pantalon",
                     "sweat", "doudoune", "chemise", "legging", "pyjama", "sous-vêtement", "chaussettes",
                     "kiabi", "h&m", "zara", "celio", "jules", "okaïdi", "vêtement", "levi's",
                     "tommy hilfiger", "lacoste", "ralph lauren", "petit bateau", "jogging", "parka"],
    "👟 chaussures": ["chaussure", "basket", "sneaker", "botte", "sandale", "mocassin", "pantoufle",
                      "nike", "adidas", "puma", "new balance", "reebok", "converse", "vans",
                      "skechers", "asics", "timberland", "birkenstock", "crocs", "salomon"],
    "🧼 entretien maison": ["lessive", "adoucissant", "nettoyant", "détergent", "éponge", "balai",
                            "serpillière", "essuie-tout", "papier toilette", "sacs poubelle",
                            "javel", "ariel", "persil", "paic", "sanytol", "lave-vaisselle",
                            "vanish", "entretien", "désinfectant", "liquide vaisselle"],
    "✏️ fournitures scolaires": ["cahier", "stylo", "crayon", "trousse", "cartable", "sac à dos",
                                 "classeur", "feutre", "surligneur", "calculatrice", "bic", "stabilo",
                                 "clairefontaine", "oxford", "fournitures", "scolaire", "agenda",
                                 "compas", "gomme", "papeterie"],
}

FOOD_EXCLUDE = [
    "alimentaire", "boisson", "bière", "biere", "vin", "champagne", "whisky", "rhum", "vodka",
    "café en grains", "café moulu", "capsules de café", "thé", "chocolat", "bonbon", "biscuit",
    "céréales", "pâtes", "riz", "conserve", "huile d'olive", "fromage", "viande", "poisson",
    "surgelé", "pizza", "yaourt", "jus de fruit", "soda", "coca-cola", "snack", "chips", "épicerie",
    "pâtisserie", "boulangerie", "burger", "kebab", "restaurant", "uber eats", "deliveroo",
    "too good to go", "fruits", "légumes", "croquettes", "foie gras", "saumon", "jambon", "nutella",
    "kinder", "haribo", "lindt", "red bull", "monster energy", "eau minérale", "compléments alimentaires",
]

NON_PRODUCT_EXCLUDE = [
    "forfait", "abonnement", "voyage", "hôtel", "hotel", "vol aller", "assurance", "vpn", "crypto",
    "banque", "prêt", "mutuelle", "parrainage", "location", "billet", "concert", "séjour", "croisière",
    "netflix", "disney+", "spotify", "prime video", "canal+",
]

FOREIGN_OR_DIGITAL_EXCLUDE = [
    "steam", "epic games", "gog.com", "humble bundle", "ubisoft connect", "eshop", "playstation store",
    "xbox store", "game pass", "clé cd", "cd key", "dématérialisé", "dlc", "aliexpress", "temu", "shein",
    "amazon.com", "amazon.de", "amazon.it", "amazon.es", "amazon.co.uk", "amazon uk", "amazon allemagne",
    "ebay.com", "walmart", "target.com", "in english", "disponible en anglais", "audio anglais",
]

FOREIGN_MERCHANTS = {"aliexpress", "temu", "shein", "walmart", "banggood", "gearbest", "ebay.com"}

HEAVY_EXCLUDE = [
    "téléviseur", "tv", "réfrigérateur", "frigo", "congélateur", "lave-linge", "sèche-linge",
    "cuisinière", "canapé", "armoire", "commode", "matelas", "sommier", "vélo", "trottinette",
    "tondeuse", "barbecue", "trampoline", "tapis de course", "table de ping-pong", "meuble",
    "bibliothèque", "étagère de rangement", "piscine", "spa gonflable", "lit superposé",
]

BRANDS = [
    "lego", "playmobil", "barbie", "hot wheels", "nerf", "fisher-price", "vtech", "smoby", "mattel",
    "schleich", "ravensburger", "clementoni", "hasbro", "bruder", "simba", "hape", "ecoiffier",
    "tonies", "kapla", "mega bloks", "play-doh", "furby", "monopoly", "dobble", "asmodee",
    "tefal", "moulinex", "rowenta", "krups", "philips", "russell hobbs", "magimix", "kitchenaid",
    "ninja", "seb", "delonghi", "de'longhi", "bosch", "siemens", "braun", "dyson", "calor",
    "babyliss", "remington", "oral-b", "xiaomi", "kärcher", "karcher", "black+decker", "bissell",
    "domo", "lagrange", "klarstein", "cecotec", "proscenic", "beurer", "medisana", "sanitas",
    "ikea", "brabantia", "joseph joseph", "tupperware", "lock&lock", "wmf", "zwilling", "le creuset",
    "bic", "stabilo", "clairefontaine", "oxford", "pilot", "staedtler", "faber-castell", "maped",
    "hp", "canon", "epson", "brother", "casio", "texas instruments", "paper mate", "uniball",
    "tommee tippee", "chicco", "babymoov", "avent", "nuk", "mam", "cybex", "maxi-cosi",
    "dim", "playtex", "triumph", "sloggi", "chantelle", "petit bateau", "lacoste", "levi's",
    "tommy hilfiger", "calvin klein", "nike", "adidas", "puma", "reebok", "new balance",
]

EN_STOPWORDS = {"the", "and", "with", "for", "free", "off", "get", "your", "from", "sale",
                "deal", "buy", "save", "shipping", "only"}


# ================================================================== OUTILS ==
LB = r"(?<![\wéèêëàâùûçôîï'-])"
RB = r"(?![\wéèêëàâùûçôîï-])"


def word_re(words):
    """Regex « mots entiers » (évite que 'seb' matche 'sebastien'), pluriel s/x toléré."""
    alts = "|".join(re.escape(w.lower()) for w in sorted(words, key=len, reverse=True))
    return re.compile(f"{LB}(?:{alts})(?:s|x)?{RB}", re.I)


CAT_RE = {name: word_re(ws) for name, ws in CATEGORIES.items()}
FOOD_RE = word_re(FOOD_EXCLUDE)
NONPROD_RE = word_re(NON_PRODUCT_EXCLUDE)
FOREIGN_RE = word_re(FOREIGN_OR_DIGITAL_EXCLUDE)
PRIORITY_RE = word_re(PRIORITY_MERCHANTS)
HEAVY_RE = word_re(HEAVY_EXCLUDE)
BRAND_RE = word_re(BRANDS)

NUM = r"(\d{1,4}(?:[ .]\d{3})*(?:[.,]\d{1,2})?)"
PRICE_RE = re.compile(NUM + r"\s?(?:€|eur)", re.I)
OLD_RE = re.compile(
    r"(?:au lieu de|prix (?:habituel|conseill[ée]|initial|barr[ée]|normal|public)|[ée]tait(?: à)?|valeur)"
    r"\s*:?\s*" + NUM + r"\s?(?:€|eur)", re.I)
PCT_RE = re.compile(r"-\s?(\d{2,3})\s?%")
UP_TO_RE = re.compile(r"jusqu['’]?\s?à\s*-?\s?\d{2,3}\s?%", re.I)
SECOND_RE = re.compile(
    r"(\b2\s?(?:e|è?me|nd)\b|\bdeuxi[èe]me\b|\bsecond\b)[^.]{0,30}(offert|gratuit|-\s?\d{2,3}\s?%)"
    r"|\b\d\s?achet[ée]s?\s?[,:=]?\s?\d\s?offert"
    r"|\b(?:1|un)\s?achet[ée]\s?[,:=]?\s?(?:1|un)\s?offert"
    r"|\b2\s?pour\s?1\b", re.I)
CASHBACK_RE = re.compile(
    r"(\d{2,3})\s?%[^.]{0,40}(?:cagnott|fid[ée]lit)|(?:cagnott|fid[ée]lit)[^.]{0,40}?(\d{2,3})\s?%", re.I)


def clean(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def to_float(s):
    s = s.replace(" ", "")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


def merchant_info(entry):
    """Récupère marchand + prix depuis la balise <pepper:merchant> si présente."""
    m = entry.get("pepper_merchant")
    name = price = None
    if isinstance(m, dict):
        name, price = m.get("name"), m.get("price")
    elif isinstance(m, str):
        name = m
    return (name or "").strip(), (price or "").strip()


def analyse_offer(text, price_hint="", min_pct=None):
    """Retourne (raisons, pct_max, prix_actuel, ancien_prix, profit_estimé)."""
    t = UP_TO_RE.sub(" ", text)
    reasons, best = [], 0

    announced = [int(p) for p in PCT_RE.findall(t)]
    if announced:
        best = max(announced)

    new_price = old_price = None
    m_old = OLD_RE.search(t)
    if m_old:
        old_price = to_float(m_old.group(1))
    m_new = PRICE_RE.search(price_hint or "") or PRICE_RE.search(t)
    if m_new:
        new_price = to_float(m_new.group(1))

    if old_price and new_price and 0 < new_price < old_price:
        best = max(best, round((old_price - new_price) / old_price * 100))
    else:
        old_price = None  # incohérent : on ne l'affiche pas

    profit = None
    ref_price = old_price
    if not ref_price and new_price and 30 <= best <= 90:
        ref_price = new_price / (1 - best / 100)  # prix de référence déduit de la remise annoncée
    if RESALE_MODE and ref_price and new_price:
        resale = ref_price * RESALE_FACTOR
        est = resale * (1 - AMAZON_FEE_RATE - TAX_RATE) - FIXED_COSTS - new_price
        roi = est / new_price * 100
        if est >= MIN_PROFIT and roi >= MIN_ROI:
            profit = est
            reasons.append(f"profit estimé ~{est:.0f} € (ROI {roi:.0f} %, revente x{resale / new_price:.1f})")

    if best >= (min_pct or MIN_PERCENT):
        reasons.append(f"-{best} %")
    if SECOND_RE.search(t):
        reasons.append("remise sur le 2e article")
    cb = [int(g) for m in CASHBACK_RE.finditer(t) for g in m.groups() if g and g.isdigit()]
    if cb and max(cb) >= MIN_CASHBACK:
        reasons.append(f"{max(cb)} % en cagnotte fidélité")
    if RESALE_MODE:
        if ref_price and new_price and profit is None:
            reasons = []  # prix connus mais marge insuffisante : on ne l'envoie pas
        elif REQUIRE_PRICES and not (ref_price and new_price):
            reasons = []  # prix illisibles : impossible de vérifier la marge
    return (" + ".join(reasons) or None), best, new_price, old_price, profit


def detect_category(text):
    for name, rx in CAT_RE.items():
        if rx.search(text):
            return name
    return None


def is_excluded(text, merchant):
    if merchant and any(f in merchant.lower() for f in FOREIGN_MERCHANTS):
        return True
    if FOOD_RE.search(text) or NONPROD_RE.search(text) or FOREIGN_RE.search(text) or HEAVY_RE.search(text):
        return True
    words = re.findall(r"[a-z']+", text.lower())
    return sum(w in EN_STOPWORDS for w in words) >= 3


def norm_title(title):
    return "t:" + re.sub(r"[^a-z0-9]+", "", title.lower())[:80]


def fmt_price(p):
    return f"{p:.2f}".replace(".", ",").rstrip("0").rstrip(",") + " €"


def load_seen():
    try:
        return set(json.loads(SEEN_FILE.read_text()))
    except Exception:
        return set()


def save_seen(seen):
    SEEN_FILE.write_text(json.dumps(sorted(seen)[-6000:]))


def send_telegram(msg, dry):
    if dry:
        print(msg, "\n" + "-" * 40)
        return True
    token = os.environ["TELEGRAM_TOKEN"]
    # TELEGRAM_CHAT_ID peut contenir plusieurs identifiants séparés par des virgules
    chats = [c.strip() for c in os.environ["TELEGRAM_CHAT_ID"].split(",") if c.strip()]
    any_ok = False
    for chat in chats:
        for _ in range(3):
            try:
                r = requests.post(
                    f"https://api.telegram.org/bot{token}/sendMessage",
                    data={"chat_id": chat, "text": msg, "parse_mode": "HTML"}, timeout=20)
            except requests.RequestException as exc:
                print("Réseau Telegram :", exc)
                time.sleep(3)
                continue
            if r.ok:
                any_ok = True
                break
            if r.status_code == 429:
                time.sleep(r.json().get("parameters", {}).get("retry_after", 5) + 1)
                continue
            print(f"Erreur Telegram ({chat}) :", r.text)
            break
    return any_ok


def send_whatsapp(msg, dry):
    """Envoi WhatsApp via CallMeBot (service gratuit, usage perso).
    Secret WHATSAPP_RECIPIENTS = "33612345678:CLE1,33698765432:CLE2"
    """
    raw = os.environ.get("WHATSAPP_RECIPIENTS", "").strip()
    if not raw or dry:
        return
    text = html.unescape(re.sub(r"</?b>", "*", msg))
    for item in raw.split(","):
        if ":" not in item:
            continue
        phone, key = item.strip().split(":", 1)
        phone = "+" + re.sub(r"\D", "", phone)
        try:
            r = requests.get("https://api.callmebot.com/whatsapp.php",
                             params={"phone": phone, "text": text, "apikey": key.strip()},
                             timeout=30)
            if not r.ok:
                print(f"WhatsApp {phone} : erreur {r.status_code}")
        except requests.RequestException as exc:
            print(f"WhatsApp {phone} : {exc}")
        time.sleep(2)


def deliver(msg, dry):
    ok = send_telegram(msg, dry)
    if ok:
        send_whatsapp(msg, dry)
    return ok


def build_message(title, link, offer, cat, merchant, price, old):
    lines = [f"<b>{html.escape(title)}</b>", f"🏷️ {html.escape(offer)}  •  {cat}"]
    bits = []
    if price:
        bits.append(f"💶 {fmt_price(price)}" + (f" (au lieu de {fmt_price(old)})" if old else ""))
    if merchant:
        bits.append(f"🏪 {html.escape(merchant)}")
    if bits:
        lines.append("  ".join(bits))
    if "profit estimé" in offer:
        lines.append("⚠️ estimation : vérifie le prix de revente (Amazon / Keepa)")
    lines.append(link)
    return "\n".join(lines)


# ================================================================ PRINCIPAL ==
def run_once(dry=False):
    seen = load_seen()
    candidates, ok_feeds, queued, dead = [], 0, set(), []

    for url in FEEDS:
        try:
            feed = feedparser.parse(url, agent="Mozilla/5.0 (bot-bons-plans)")
        except Exception as exc:
            print("Flux en erreur :", url, exc)
            continue
        if not feed.entries:
            dead.append(url)
            continue
        ok_feeds += 1

        for e in feed.entries:
            uid = e.get("id") or e.get("link")
            title = clean(e.get("title", ""))
            if not uid or not title:
                continue
            tkey = norm_title(title)
            if uid in seen or tkey in seen or uid in queued or tkey in queued:
                continue

            merchant, mprice = merchant_info(e)
            body = clean(e.get("summary", ""))
            text = f"{title} {body} {merchant}"

            verdict = None
            if not is_excluded(text, merchant):
                priority = bool(PRIORITY_RE.search(text))
                offer, pct, price, old, profit = analyse_offer(
                    text, price_hint=f"{mprice} {title}",
                    min_pct=PRIORITY_MIN_PERCENT if priority else None)
                if price is not None and not (MIN_BUY_PRICE <= price <= MAX_BUY_PRICE):
                    offer = None
                cat = detect_category(text)
                brand = BRAND_RE.search(text)
                if REQUIRE_KNOWN_BRAND and not brand:
                    offer = None
                if offer and (cat or not ONLY_LISTED_CATEGORIES):
                    verdict = ((profit or 0) + pct * 0.2, uid, tkey, build_message(
                        title, e.get("link", ""), offer, ("⭐ " if priority else "") + (cat or "📦 autre")
                        + (f" • 🔖 {brand.group(0).title()}" if brand else ""),
                        merchant, price, old))
            if verdict:
                candidates.append(verdict)
                queued.update({uid, tkey})
            else:
                seen.update({uid, tkey})  # rejetée : on ne la réétudie plus

    # Meilleures remises d'abord ; ce qui dépasse le plafond part au prochain passage
    candidates.sort(key=lambda c: -c[0])
    sent = 0
    for pct, uid, tkey, msg in candidates[:MAX_PER_RUN]:
        if deliver(msg, dry):
            seen.update({uid, tkey})
            sent += 1
            if not dry:
                time.sleep(1)
    save_seen(seen)
    if dead:
        print("Flux vides ou inaccessibles :", ", ".join(u.rsplit("/", 1)[-1] for u in dead))
    print(f"[{time.strftime('%H:%M:%S')}] flux OK: {ok_feeds}/{len(FEEDS)} | "
          f"{sent} envoyée(s) | {max(0, len(candidates) - MAX_PER_RUN)} en attente.")


if __name__ == "__main__":
    dry = "--dry" in sys.argv
    if "--once" in sys.argv or dry:
        run_once(dry)
    else:
        while True:
            try:
                run_once()
            except Exception as exc:
                print("Erreur :", exc)
            time.sleep(INTERVAL_SECONDS)

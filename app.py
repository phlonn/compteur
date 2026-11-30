"""Suivi de consommation (électricité, eau, gaz) à partir de photos des compteurs (Google Drive + Claude).

Lancement sur le PC :  lancer.bat   —   version en ligne : Streamlit Community Cloud (voir README).
"""

from __future__ import annotations

import hmac
import os

import anthropic
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import core
import drive
import reader
import stockage
from reader import read_meter

st.set_page_config(page_title="Mes compteurs", page_icon="⚡", layout="wide")
TITRE = "🏠 Mes compteurs"

# Couleurs des séries (palette de référence, ordre fixe) et habillage discret.
COL_JOUR = "#2a78d6"  # bleu
COL_NUIT = "#eb6834"  # orange
GRID = "rgba(137,135,129,0.25)"
SURFACE_GAP = "rgba(252,252,251,1)"

EN_LIGNE = drive.en_ligne()

# --- Mot de passe (version en ligne) ---------------------------------------------
MDP = core.secret("mot_de_passe")
if MDP and not st.session_state.get("autorise"):
    st.title(TITRE)
    saisie = st.text_input("Mot de passe", type="password")
    if saisie:
        if hmac.compare_digest(saisie.encode(), str(MDP).encode()):
            st.session_state.autorise = True
            st.rerun()
        st.error("Mot de passe incorrect.")
    st.stop()

# --- Données : relevés et réglages partagés, enregistrés dans Google Drive --------
if "donnees" not in st.session_state:
    try:
        with st.spinner("Chargement des relevés depuis Google Drive…"):
            st.session_state.donnees = stockage.charger()
    except drive.DriveError as e:
        st.error(str(e))
        st.stop()
readings, reglages, avertissement = st.session_state.donnees
COMPTEURS: list[dict] = reglages["compteurs"]
cle_locale = core.load_config().get("anthropic_api_key", "")
if avertissement:
    st.warning(avertissement)


def sauver() -> bool:
    """Enregistre relevés et réglages dans Google Drive (et en copie sur le PC)."""
    try:
        stockage.enregistrer(readings, reglages)
    except Exception as e:
        st.error(f"Enregistrement dans Google Drive impossible : {e}")
        return False
    st.session_state.donnees = (readings, reglages, None)
    return True


# --- Choix du compteur ------------------------------------------------------------
st.title(TITRE)
noms = {c["id"]: f"{core.TYPES[core.type_de(c)]['icone']} {c['nom']}" for c in COMPTEURS}
sel = st.segmented_control(
    "Compteur", list(noms), format_func=noms.get, default=COMPTEURS[0]["id"],
    key="compteur_sel", label_visibility="collapsed",
) or COMPTEURS[0]["id"]
cfg = next(c for c in COMPTEURS if c["id"] == sel)  # réglages du compteur affiché (modifiés en place)
TYPE = core.TYPES[core.type_de(cfg)]
SIMPLE = core.simple(cfg)  # eau, gaz : un seul index en m³
U = TYPE["unite"]
# Relevé officiel : ORES pour l'électricité et le gaz, le distributeur pour l'eau.
CALOS = [c for c in COMPTEURS if core.type_de(c) == "calo"][:2]  # un décompteur par appartement
REPART = core.type_de(cfg) in ("gaz", "calo") and len(CALOS) == 2
SOUS_EAU = next((c for c in COMPTEURS if core.type_de(c) == "deceau"), None)  # décompteur d'eau du 31
REF = "le relevé officiel" if core.type_de(cfg) in ("eau", "calo", "deceau") else "ORES"
REF_TITRE = {"eau": "Relevé officiel du distributeur", "calo": "Relevé de référence",
             "deceau": "Relevé de référence"}.get(
    core.type_de(cfg), "Relevé officiel ORES")
st.caption(
    f"{TYPE['libelle']}{' n° ' + cfg['compteur_suivi'] if cfg['compteur_suivi'] else ''} — "
    f"photos du dossier Drive « {cfg['dossier_drive']} », lues automatiquement."
)

# --- Barre latérale : réglages ---------------------------------------------------
with st.sidebar:
    st.header(f"Réglages — {cfg['nom']}")
    name = st.text_input("Nom affiché", value=cfg["nom"], key=f"nom_{sel}")
    folder = st.text_input("Dossier Google Drive", value=cfg["dossier_drive"], key=f"dossier_{sel}")
    meter = st.text_input(
        "N° du compteur",
        value=cfg["compteur_suivi"],
        key=f"numero_{sel}",
        help="Imprimé après « № ». Une photo d'un de vos autres compteurs lui est rangée automatiquement ; "
        "celle d'un compteur inconnu est exclue. Vide = toutes.",
    )
    solar = False if SIMPLE else st.checkbox(
        "Panneaux solaires (le compteur tourne à l'envers)",
        value=cfg["solaire"],
        key=f"solaire_{sel}",
        help="Les index peuvent alors baisser : l'application affiche la consommation nette.",
    )
    ref_cfg = cfg["reference"]
    with st.expander(REF_TITRE, expanded=not ref_cfg.get("date")):
        st.caption(f"Point de départ de l'onglet « Depuis {REF} » (facture, relevé du distributeur…).")
        ref_date = st.date_input(
            "Date du relevé",
            value=pd.Timestamp(ref_cfg["date"]).date() if ref_cfg.get("date") else None,
            format="DD/MM/YYYY",
            key=f"ref_date_{sel}",
        )
        if SIMPLE:
            ref_i = st.number_input(f"Index ({U})", value=ref_cfg.get("index"), step=1.0,
                                    format="%.3f", key=f"ref_i_{sel}")
        ref_calo = {}
        if core.type_de(cfg) == "gaz" and REPART:
            st.caption("Index des décompteurs ce même jour, pour répartir le gaz entre les appartements "
                       "(inutile si vous les avez photographiés ce jour-là) :")
            for c in CALOS:
                ref_calo[c["id"]] = st.number_input(
                    c["nom"], value=(ref_cfg.get("calo") or {}).get(c["id"]), step=1.0, format="%.3f",
                    key=f"ref_calo_{sel}_{c['id']}")
        if core.type_de(cfg) == "eau" and SOUS_EAU:
            st.caption("Index du décompteur ce même jour (inutile si vous l'avez photographié ce jour-là) :")
            ref_calo[SOUS_EAU["id"]] = st.number_input(
                SOUS_EAU["nom"], value=(ref_cfg.get("calo") or {}).get(SOUS_EAU["id"]), step=1.0, format="%.3f",
                key=f"ref_sous_{sel}")
        else:
            ref_j = st.number_input("Index jour (kWh)", value=ref_cfg.get("index_jour"), step=1.0,
                                    format="%.1f", key=f"ref_j_{sel}")
            ref_n = st.number_input("Index nuit (kWh)", value=ref_cfg.get("index_nuit"), step=1.0,
                                    format="%.1f", key=f"ref_n_{sel}")
    if EN_LIGNE:
        key = ""
        st.caption("Clé API Anthropic : définie dans les secrets de la version en ligne.")
    else:
        key = st.text_input(
            "Clé API Anthropic (tous les compteurs)",
            value=cle_locale,
            type="password",
            help="Laissez vide si la variable d'environnement ANTHROPIC_API_KEY est définie.",
        )
    if st.button("Enregistrer les réglages"):
        cfg.update(
            nom=name.strip() or cfg["nom"],
            dossier_drive=folder.strip() or cfg["dossier_drive"],
            compteur_suivi=meter.strip(),
            solaire=solar,
            reference={"date": ref_date.isoformat() if ref_date else "", "index": ref_i,
                       **({"calo": ref_calo} if ref_calo else {})} if SIMPLE else {
                "date": ref_date.isoformat() if ref_date else "",
                "index_jour": ref_j,
                "index_nuit": ref_n,
            },
        )
        if not EN_LIGNE:  # la clé API reste sur le PC, elle n'est pas envoyée dans Drive
            local = core.load_config()
            local["anthropic_api_key"] = cle_locale = key.strip()
            core.save_config(local)
        if sauver():
            st.toast("Réglages enregistrés.", icon="✅")
            st.rerun()

    st.divider()
    st.subheader("Google Drive")
    if EN_LIGNE:
        st.write("✅ Connecté (version en ligne)")
    elif drive.is_connected():
        st.write("✅ Connecté")
        if st.button("Se déconnecter"):
            drive.disconnect()
            st.session_state.pop("donnees", None)
            st.rerun()
    else:
        st.write("Pas encore connecté : la synchronisation ouvrira la page de connexion Google.")

api_key = core.secret("anthropic_api_key") or cle_locale or os.environ.get("ANTHROPIC_API_KEY")

# --- Synchronisation (tous les compteurs) ------------------------------------------
if st.button("🔄 Synchroniser les nouvelles photos", type="primary"):
    if not api_key:
        st.error("Ajoutez votre clé API Anthropic dans les réglages (barre latérale).")
    else:
        try:
            lues = 0
            for m in COMPTEURS:
                with st.spinner(f"Connexion à Google Drive ({m['nom']})…"):
                    try:
                        folder_id = drive.find_folder(m["dossier_drive"])
                    except drive.DriveError as e:
                        st.warning(f"{m['nom']} : {e}")
                        continue
                    photos = drive.list_photos(folder_id)
                new = [p for p in photos if p["id"] not in readings]
                if not new:
                    continue
                core.PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
                bar = st.progress(0.0, text=f"{m['nom']} : analyse des photos…")
                for i, p in enumerate(new, start=1):
                    bar.progress((i - 1) / len(new), text=f"{m['nom']} : {p['name']} ({i}/{len(new)})")
                    data = drive.download(p["id"])
                    (core.PHOTOS_DIR / p["id"]).write_bytes(data)
                    lecture = read_meter(data, api_key=api_key, type_=core.type_de(m))
                    # Une photo d'un autre de vos compteurs, mise dans le mauvais dossier, lui est rangée.
                    cible = core.compteur_du_numero(COMPTEURS, lecture.numero_compteur) or m
                    if core.type_de(cible) != core.type_de(m):  # autre genre de compteur : relue comme il faut
                        lecture = read_meter(data, api_key=api_key, type_=core.type_de(cible))
                    rec = {
                        "name": p["name"],
                        "taken_at": p["taken_at"],
                        "date_fiable": p["date_fiable"],
                        **lecture.model_dump(),
                        "compteur": cible["id"],
                        "exclure": False,
                        "analyse_le": core.now_iso(),
                    }
                    reason = core.auto_exclusion(rec, cible)
                    if reason:
                        rec["exclure"] = True
                        rec["remarque"] = f"{reason} {rec['remarque']}".strip()
                    readings[p["id"]] = rec
                    if not sauver():  # sauvegarde à chaque photo
                        st.stop()
                    lues += 1
                bar.progress(1.0, text=f"{m['nom']} : terminé")
            if lues:
                st.success(f"{lues} nouvelle(s) photo(s) analysée(s).")
            else:
                st.info("Aucune nouvelle photo.")
        except drive.DriveError as e:
            st.error(str(e))
        except anthropic.AuthenticationError:
            st.error("Clé API Anthropic refusée. Vérifiez-la dans les réglages.")
        except anthropic.RateLimitError:
            st.error("Trop de requêtes vers Claude. Réessayez dans une minute (les photos déjà lues sont conservées).")
        except anthropic.APIConnectionError:
            st.error("Impossible de joindre Claude. Vérifiez votre connexion internet.")
        except anthropic.APIStatusError as e:
            st.error(f"Erreur de l'API Claude ({e.status_code}) : {e.message}")

# --- Nouveau relevé : photo prise dans l'application ---------------------------------
with st.expander(f"📷 Nouveau relevé : photographier le compteur ({cfg['nom']})",
                 expanded="lecture" in st.session_state):
    st.caption(
        "Sur téléphone, le bouton propose l'appareil photo. La photo est lue par Claude, vous vérifiez les index, "
        f"puis elle est rangée automatiquement dans votre Google Drive (dossier « {cfg['dossier_drive']} »)."
    )
    up = st.file_uploader(
        "Prendre ou choisir une photo du compteur",
        type=["jpg", "jpeg", "png", "heic", "heif", "webp"],
        key=f"photo_{sel}_{st.session_state.get('n_photo', 0)}",
    )
    lec = st.session_state.get("lecture")
    if up is not None and (not lec or lec["fid"] != up.file_id or lec.get("sel") != sel):
        lec = None
        if not api_key:
            st.error("Ajoutez votre clé API Anthropic dans les réglages (barre latérale).")
        else:
            try:
                with st.spinner("Claude lit le compteur…"):
                    jpeg, date_exif = reader.preparer_photo(up.getvalue())
                    lecture = read_meter(jpeg, api_key=api_key, type_=core.type_de(cfg))
                    autre = core.compteur_du_numero(COMPTEURS, lecture.numero_compteur)
                    if autre and core.type_de(autre) != core.type_de(cfg):  # autre genre de compteur
                        lecture = read_meter(jpeg, api_key=api_key, type_=core.type_de(autre))
                lec = st.session_state.lecture = {
                    "fid": up.file_id, "sel": sel, "jpeg": jpeg, "date": date_exif, "lecture": lecture.model_dump()
                }
            except anthropic.AuthenticationError:
                st.error("Clé API Anthropic refusée. Vérifiez-la dans les réglages.")
            except anthropic.RateLimitError:
                st.error("Trop de requêtes vers Claude. Réessayez dans une minute.")
            except anthropic.APIConnectionError:
                st.error("Impossible de joindre Claude. Vérifiez la connexion internet.")
            except anthropic.APIStatusError as e:
                st.error(f"Erreur de l'API Claude ({e.status_code}) : {e.message}")
            except Exception as e:
                st.error(f"Photo illisible : {e}")
    if up is None:
        lec = None
    if lec:
        l = lec["lecture"]
        connu = core.compteur_du_numero(COMPTEURS, l["numero_compteur"])
        cible = connu or cfg
        inconnu = connu is None and core.auto_exclusion(l, cfg) is not None
        if cible is not cfg:
            st.info(f"Cette photo est celle du **{cible['nom']}** (n° {l['numero_compteur']}) : elle lui sera rangée.")
        if inconnu:
            st.warning(f"Compteur inconnu (n° {l['numero_compteur']}) : le relevé sera exclu des calculs.")
        quand = lec["date"] or pd.Timestamp.now(tz=core.FUSEAU).tz_localize(None).to_pydatetime()
        with st.form("confirmer_photo"):
            c_img, c_val = st.columns([1, 1])
            c_img.image(lec["jpeg"], width="stretch")
            with c_val:
                d = st.date_input("Date du relevé", value=quand.date(), format="DD/MM/YYYY")
                t = st.time_input("Heure", value=quand.time().replace(second=0, microsecond=0))
                if not lec["date"]:
                    st.caption("Photo sans date : l'heure actuelle est proposée. Corrigez-la si la photo est plus ancienne.")
                if core.simple(cible):
                    i = st.number_input(f"Index ({core.TYPES[core.type_de(cible)]['unite']})",
                                        value=l.get("index"), step=1.0, format="%.3f")
                else:
                    j = st.number_input("Index jour ☀ (kWh)", value=l.get("index_jour"), step=1.0, format="%.1f")
                    n = st.number_input("Index nuit ☾ (kWh)", value=l.get("index_nuit"), step=1.0, format="%.1f")
                st.caption(f"Confiance de la lecture : {l['confiance']}. {l['remarque']}")
            b1, b2 = st.columns(2)
            ok = b1.form_submit_button("💾 Enregistrer le relevé", type="primary", width="stretch")
            annuler = b2.form_submit_button("Abandonner", width="stretch")
        if annuler:
            st.session_state.pop("lecture", None)
            st.session_state.n_photo = st.session_state.get("n_photo", 0) + 1
            st.rerun()
        if ok:
            date = pd.Timestamp.combine(d, t).to_pydatetime()
            nom = f"{core.TYPES[core.type_de(cible)]['fichier']}_{date:%Y-%m-%d_%H-%M}.jpg"
            valeurs = {"index": i} if core.simple(cible) else {"index_jour": j, "index_nuit": n}
            try:
                with st.spinner("Envoi de la photo dans Google Drive…"):
                    photo = reader.jpeg_avec_date(lec["jpeg"], date)
                    fid = drive.upload_photo(photo, nom, drive.find_folder(cible["dossier_drive"]))
            except Exception as e:
                st.error(f"Envoi dans Google Drive impossible : {e}")
            else:
                core.PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
                (core.PHOTOS_DIR / fid).write_bytes(photo)
                readings[fid] = {
                    **l,
                    "name": nom,
                    "taken_at": date.isoformat(),
                    "date_fiable": True,
                    **valeurs,
                    "compteur": cible["id"],
                    "exclure": inconnu or any(v is None for v in valeurs.values()),
                    "analyse_le": core.now_iso(),
                    "source": "photo prise dans l'application",
                }
                if sauver():
                    st.session_state.pop("lecture", None)
                    st.session_state.n_photo = st.session_state.get("n_photo", 0) + 1
                    st.toast(f"Relevé enregistré, photo rangée dans « {cible['dossier_drive']} ».", icon="✅")
                    st.rerun()

df = core.readings_frame({k: r for k, r in readings.items() if r.get("compteur") == sel}, simple=SIMPLE)
SOLAR = bool(cfg["solaire"]) and not SIMPLE
per = core.periods(df, solaire=SOLAR)
REF_IDX = core.reference(cfg)  # relevé officiel {date, index_jour, index_nuit} ou None


def val(v: float, sign: bool = True, dec: int = 0) -> str:
    """Format français : espace pour les milliers, virgule décimale. En m³, deux décimales de plus (litres)."""
    d = dec + {"m³": 2, "unités": 3}.get(U, 0)
    return f"{v:{'+' if sign else ''},.{d}f}".replace(",", " ").replace(".", ",") + f" {U}"


def index_txt(r) -> str:
    """Index d'un relevé, en clair."""
    if SIMPLE:
        return f"index {val(r['index_jour'], False, 1)}"
    return f"jour {val(r['index_jour'], False, 1)} — nuit {val(r['index_nuit'], False, 1)}"

if df.empty:
    st.info(
        f"Aucun relevé pour « {cfg['nom']} ». Déposez des photos de ce compteur dans le dossier "
        f"« {cfg['dossier_drive']} » de votre Google Drive, puis cliquez sur Synchroniser."
    )
    st.stop()

# --- Indicateurs -----------------------------------------------------------------
valid = per[~per["anomalie"]] if not per.empty else per
ok = df[(~df["exclure"]) & df["index_jour"].notna() & df["index_nuit"].notna()].sort_values("date")
NET = "Bilan net" if SOLAR else "Consommation"
c1, c2, c3 = st.columns(3)
if not ok.empty:
    last = ok.iloc[-1]
    c1.metric("Dernier relevé", last["date"].strftime("%d/%m/%Y"),
              help=index_txt(last).capitalize())
if not valid.empty:
    lp = valid.iloc[-1]
    c2.metric(f"{NET} depuis le relevé précédent", val(lp["total_kwh"]),
              help=f"Du {lp['debut']:%d/%m/%Y} au {lp['fin']:%d/%m/%Y}")
    first = ok.iloc[0]
    c3.metric(f"{NET} depuis le premier relevé",
              val((last["index_jour"] - first["index_jour"]) + (last["index_nuit"] - first["index_nuit"])),
              help=f"Du {first['date']:%d/%m/%Y} au {last['date']:%d/%m/%Y}")
else:
    c2.metric(f"{NET} depuis le relevé précédent", "—", help="Il faut au moins deux relevés lisibles.")

if not per.empty and per["anomalie"].any():
    st.warning(
        "Certains index diminuent d'un relevé à l'autre : probable erreur de lecture. "
        "Corrigez-les ou excluez-les dans l'onglet « Relevés »."
    )


def style(fig: go.Figure, ytitle: str) -> go.Figure:
    fig.update_layout(
        height=420,
        margin=dict(l=10, r=10, t=30, b=10),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, traceorder="normal"),
        hovermode="x unified",
        barmode="relative",  # empile correctement les valeurs négatives (production nette)
        barcornerradius=4,
        bargap=0.35,
        plot_bgcolor="rgba(0,0,0,0)",
        paper_bgcolor="rgba(0,0,0,0)",
    )
    fig.update_yaxes(title=ytitle, gridcolor=GRID, zeroline=True, zerolinecolor="#c3c2b7",
                     zerolinewidth=1, rangemode="normal" if SOLAR else "tozero")
    fig.update_xaxes(showgrid=False)
    return fig


def since_reference(rows: pd.DataFrame) -> pd.Series | None:
    """Écart cumulé entre le relevé officiel et l'index de fin de chaque ligne."""
    r = REF_IDX
    if r is None:
        return None
    start = pd.Timestamp(r["date"])
    net = (rows["fin_jour"] - r["index_jour"]) + (rows["fin_nuit"] - r["index_nuit"])
    return pd.Series(
        [val(v, dec=1) if fin.normalize() >= start else "—" for v, fin in zip(net, rows["fin"])],
        index=rows.index,
    )


def nombre(v, unite: str, dec: int) -> str:
    if v is None or pd.isna(v):
        return "—"
    return f"{v:,.{dec}f}".replace(",", " ").replace(".", ",") + f" {unite}"


def pct(v) -> str:
    return "—" if v is None or pd.isna(v) else f"{v * 100:.1f} %".replace(".", ",")


def trame(c: dict | None) -> pd.DataFrame:
    """Relevés d'un compteur à un index."""
    return core.readings_frame({k: r for k, r in readings.items() if c and r.get("compteur") == c["id"]}, simple=True)


# --- Gaz : m³ de chaque appartement depuis le relevé ORES, d'après les décompteurs ---------
if core.type_de(cfg) == "gaz" and REPART:
    ca, cb = CALOS
    st.subheader(f"Gaz de chaque appartement depuis {REF}")
    if REF_IDX is None:
        st.info("Indiquez le relevé officiel ORES (date et index) dans la barre latérale.")
    else:
        rc = cfg["reference"].get("calo") or {}
        dep, manque = core.repartition_depuis(trame(ca), trame(cb), df, REF_IDX["date"], REF_IDX["index_jour"],
                                              rc.get(ca["id"]), rc.get(cb["id"]))
        d_ref = pd.Timestamp(REF_IDX["date"])
        if manque:
            st.info(
                f"Il manque l'index de « {ca['nom']} » et de « {cb['nom']} » au {d_ref:%d/%m/%Y}, jour du relevé ORES. "
                "Saisissez-les dans la barre latérale (rubrique Relevé officiel ORES), ou ajoutez des photos "
                "des deux décompteurs prises ce jour-là."
            )
        elif dep.empty:
            st.info(
                f"Aucun jour depuis le {d_ref:%d/%m/%Y} où le gaz et les deux décompteurs ont tous trois été "
                "photographiés. Photographiez-les le même jour."
            )
        else:
            der = dep.iloc[-1]
            st.caption(f"Du relevé ORES du {d_ref:%d/%m/%Y} au {der['date']:%d/%m/%Y} "
                       "(dernier jour où le gaz et les deux décompteurs ont été photographiés).")
            g1, g2, g3 = st.columns(3)
            g1.metric(ca["nom"], nombre(der["gaz_a"], "m³", 2), help=f"Part : {pct(der['part_a'])} "
                      f"(décompteur : +{nombre(der['calo_a'], 'unités', 3)})")
            g2.metric(cb["nom"], nombre(der["gaz_b"], "m³", 2), help=f"Part : {pct(der['part_b'])} "
                      f"(décompteur : +{nombre(der['calo_b'], 'unités', 3)})")
            g3.metric("Gaz total", nombre(der["gaz"], "m³", 2), help="Index de gaz de ce jour moins l'index ORES.")
            if der["anomalie"]:
                st.warning("Un décompteur affiche moins qu'au relevé ORES : probable erreur de lecture ou de saisie.")
            if len(dep) > 1:
                with st.expander("Détail à chaque date"):
                    st.dataframe(pd.DataFrame({
                        "Date": dep["date"].dt.strftime("%d/%m/%Y"),
                        "Gaz depuis ORES": dep["gaz"].map(lambda v: nombre(v, "m³", 2)),
                        f"Part {ca['nom']}": dep["part_a"].map(pct),
                        f"Part {cb['nom']}": dep["part_b"].map(pct),
                        f"Gaz {ca['nom']}": dep["gaz_a"].map(lambda v: nombre(v, "m³", 2)),
                        f"Gaz {cb['nom']}": dep["gaz_b"].map(lambda v: nombre(v, "m³", 2)),
                    }), hide_index=True, width="stretch")
            st.caption("Gaz consommé depuis ORES × part de chaque appartement (son avance de décompteur ÷ "
                       "l'avance des deux). Rien n'est estimé : seuls les jours où les trois compteurs ont été "
                       "photographiés sont utilisés.")

# --- Eau : m³ de chaque appartement (31 = décompteur, 33 = principal − décompteur) -----------
if core.type_de(cfg) == "eau" and SOUS_EAU:
    A, B = "Spa 31", "Spa 33"
    st.subheader(f"Eau de chaque appartement depuis {REF}")
    if REF_IDX is None:
        st.info("Indiquez le relevé officiel (date et index) dans la barre latérale.")
    else:
        rs = (cfg["reference"].get("calo") or {}).get(SOUS_EAU["id"])
        dep, manque = core.eau_depuis(df, trame(SOUS_EAU), REF_IDX["date"], REF_IDX["index_jour"], rs)
        d_ref = pd.Timestamp(REF_IDX["date"])
        if manque:
            st.info(
                f"Il manque l'index du décompteur « {SOUS_EAU['nom']} » au {d_ref:%d/%m/%Y}, jour du relevé officiel. "
                "Saisissez-le dans la barre latérale, ou ajoutez une photo du décompteur prise ce jour-là."
            )
        elif dep.empty:
            st.info(f"Aucun jour depuis le {d_ref:%d/%m/%Y} où le compteur principal et le décompteur ont tous "
                    "deux été photographiés. Photographiez-les le même jour.")
        else:
            der = dep.iloc[-1]
            st.caption(f"Du relevé officiel du {d_ref:%d/%m/%Y} au {der['date']:%d/%m/%Y} "
                       "(dernier jour où les deux compteurs ont été photographiés).")
            e1, e2, e3 = st.columns(3)
            e1.metric(A, nombre(der["a"], "m³", 3), help=f"Avance du décompteur « {SOUS_EAU['nom']} ».")
            e2.metric(B, nombre(der["b"], "m³", 3), help="Consommation du compteur principal moins celle du décompteur.")
            e3.metric("Eau totale", nombre(der["total"], "m³", 3), help="Index principal de ce jour moins l'index officiel.")
            if der["anomalie"]:
                st.warning("Résultat négatif : probable erreur de lecture ou de saisie d'un index.")
            if len(dep) > 1:
                with st.expander("Détail à chaque date"):
                    st.dataframe(pd.DataFrame({
                        "Date": dep["date"].dt.strftime("%d/%m/%Y"),
                        "Eau totale": dep["total"].map(lambda v: nombre(v, "m³", 3)),
                        A: dep["a"].map(lambda v: nombre(v, "m³", 3)),
                        B: dep["b"].map(lambda v: nombre(v, "m³", 3)),
                    }), hide_index=True, width="stretch")
            st.caption(f"{A} = avance du décompteur ; {B} = avance du compteur principal − avance du décompteur. "
                       "Rien n'est estimé : seuls les jours où les deux compteurs ont été photographiés sont utilisés.")

tab_ecart, tab_ores, tab_cmp, tab_rel, *tab_rep = st.tabs(
    ["📊 Écarts entre relevés", f"📈 Depuis {REF}", "⚖️ Comparer", "📷 Relevés"]
    + (["🔀 Répartition entre appartements"] if REPART else [])
)
HOVER = "+.1f" if U == "kWh" else "+.3f"  # format des valeurs au survol des graphiques
DEPUIS_REF = f"{NET} depuis {REF}"

with tab_ores:
    r = REF_IDX
    if r is None:
        st.info(f"Indiquez le relevé officiel ({REF_TITRE}) dans la barre latérale pour afficher cette courbe.")
    else:
        start = pd.Timestamp(r["date"])
        after = ok[ok["date"].dt.normalize() >= start]
        pts = pd.concat([
            pd.DataFrame({"date": [start], "net": [0.0], "src": [REF_TITRE]}),
            pd.DataFrame({
                "date": after["date"],
                "net": (after["index_jour"] - r["index_jour"]) + (after["index_nuit"] - r["index_nuit"]),
                "src": "Photo " + after["nom"],
            }),
        ], ignore_index=True)
        st.markdown(f"**{NET} cumulé{'' if SOLAR else 'e'} depuis le relevé officiel du {start:%d/%m/%Y}**")
        if len(pts) < 2:
            st.info("Aucune photo postérieure au relevé officiel pour l'instant.")
        else:
            fig = go.Figure()
            fig.add_scatter(
                x=pts["date"], y=pts["net"], mode="lines+markers", name=NET,
                line=dict(color=COL_JOUR, width=2),
                marker=dict(size=9, color=COL_JOUR, line=dict(color=SURFACE_GAP, width=2)),
                customdata=pts[["src"]],
                hovertemplate=f"%{{x|%d/%m/%Y %H:%M}}<br>%{{y:{HOVER}}} {U}<br>%{{customdata[0]}}<extra></extra>",
            )
            last_pt = pts.iloc[-1]
            fig.add_annotation(
                x=last_pt["date"], y=last_pt["net"], text=val(last_pt["net"], dec=1),
                showarrow=False, xanchor="left", xshift=10, font=dict(size=13),
            )
            style(fig, U)
            fig.update_layout(showlegend=False, hovermode="closest", margin=dict(r=90))
            fig.update_xaxes(tickformat="%d/%m/%y")
            st.plotly_chart(fig, width="stretch")
            st.caption(
                ("Chaque point est un relevé réel : l'écart entre son index et le relevé officiel. " if SIMPLE else
                 "Chaque point est un relevé réel : l'écart entre ses index et le relevé ORES (jour + nuit). ")
                + "Les segments relient simplement les points, ils ne sont pas des mesures."
                + (" Sous zéro : vos panneaux ont produit plus que vous n'avez consommé depuis le relevé ORES." if SOLAR else "")
            )

with tab_ecart:
    if valid.empty:
        st.info("Il faut au moins deux relevés lisibles pour calculer un écart.")
    else:
        lbl = valid["debut"].dt.strftime("%d/%m/%y") + " → " + valid["fin"].dt.strftime("%d/%m/%y")
        fig = go.Figure()
        series = (("total_kwh", "Consommation", COL_JOUR),) if SIMPLE else (
            ("jour_kwh", "Jour", COL_JOUR), ("nuit_kwh", "Nuit", COL_NUIT))
        for col, name, color in series:
            fig.add_bar(
                x=lbl, y=valid[col], name=name,
                marker=dict(color=color, line=dict(color=SURFACE_GAP, width=2)),
                hovertemplate=f"{name} : %{{y:{HOVER}}} {U}<extra></extra>",
            )
        fig.update_xaxes(type="category")
        if SIMPLE:
            fig.update_layout(showlegend=False)
        st.plotly_chart(style(fig, U), width="stretch")
        st.caption(
            "Chaque barre est la différence réelle d'index entre deux relevés consécutifs, sans répartition ni moyenne."
            + (" Sous zéro : vos panneaux ont produit plus que vous n'avez consommé sur ce tarif." if SOLAR else "")
        )
        ores_col = since_reference(valid)
        st.dataframe(
            pd.DataFrame({
                "Du": valid["debut"].dt.strftime("%d/%m/%Y"),
                "Au": valid["fin"].dt.strftime("%d/%m/%Y"),
                "Jours": valid["jours"].round().astype(int),
                **({} if SIMPLE else {
                    "Jour ☀": valid["jour_kwh"].map(lambda v: val(v, dec=1)),
                    "Nuit ☾": valid["nuit_kwh"].map(lambda v: val(v, dec=1)),
                }),
                NET: valid["total_kwh"].map(lambda v: val(v, dec=1)),
                **({} if ores_col is None else {DEPUIS_REF: ores_col}),
            }),
            hide_index=True, width="stretch",
        )
        if ores_col is not None:
            r = REF_IDX
            st.caption(
                f"{DEPUIS_REF} : écart entre l'index de chaque relevé (« Au ») et le relevé officiel du "
                f"{pd.Timestamp(r['date']):%d/%m/%Y} ({index_txt(r)}). « — » pour les relevés antérieurs."
            )

with tab_cmp:
    if ok.empty:
        st.info("Aucun relevé valide à comparer.")
    else:
        fmt = lambda r: f"{r['date']:%d/%m/%Y %H:%M} — {index_txt(r)}"
        options = {fmt(r): r for _, r in ok.iterrows()}
        labels = list(options)
        MANUAL = "✏️ Saisir un relevé (facture, relevé du distributeur…)"
        left, right = st.columns(2)
        with left:
            st.markdown("**Relevé de référence**")
            ref_choice = st.selectbox("Référence", [MANUAL] + labels, label_visibility="collapsed")
            if ref_choice == MANUAL:
                first = ok.iloc[0]
                d = st.date_input("Date", value=first["date"].date(), format="DD/MM/YYYY")
                if SIMPLE:
                    rj = st.number_input(f"Index ({U})", value=float(first["index_jour"]), step=1.0, format="%.3f")
                    rn = 0.0
                else:
                    rj = st.number_input("Index jour (kWh)", value=float(first["index_jour"]), step=1.0, format="%.1f")
                    rn = st.number_input("Index nuit (kWh)", value=float(first["index_nuit"]), step=1.0, format="%.1f")
                ref = {"date": pd.Timestamp(d), "index_jour": rj, "index_nuit": rn}
            else:
                ref = options[ref_choice]
        with right:
            st.markdown("**Comparé à**")
            cur_choice = st.selectbox("Comparé à", labels[::-1], label_visibility="collapsed")
            cur = options[cur_choice]

        c = core.compare(ref, cur)
        if c["jours"] <= 0:
            st.warning("Le relevé comparé doit être postérieur au relevé de référence.")
        else:
            if SIMPLE:
                st.metric(NET, val(c["total_kwh"], dec=1))
                tableau = {
                    "": ["Index"],
                    "Référence": [val(ref["index_jour"], False, 1)],
                    "Comparé": [val(cur["index_jour"], False, 1)],
                    "Différence": [val(c["total_kwh"], dec=1)],
                }
            else:
                m1, m2, m3 = st.columns(3)
                m1.metric("Jour ☀", val(c["jour_kwh"], dec=1))
                m2.metric("Nuit ☾", val(c["nuit_kwh"], dec=1))
                m3.metric(NET, val(c["total_kwh"], dec=1))
                tableau = {
                    "": ["Jour ☀", "Nuit ☾", NET],
                    "Référence": [val(ref["index_jour"], False, 1), val(ref["index_nuit"], False, 1), ""],
                    "Comparé": [val(cur["index_jour"], False, 1), val(cur["index_nuit"], False, 1), ""],
                    "Différence": [val(c["jour_kwh"], dec=1), val(c["nuit_kwh"], dec=1), val(c["total_kwh"], dec=1)],
                }
            st.dataframe(pd.DataFrame(tableau), hide_index=True, width="stretch")
            st.caption(
                f"Du {pd.Timestamp(ref['date']):%d/%m/%Y} au {pd.Timestamp(cur['date']):%d/%m/%Y}."
                + (" Une différence négative signifie que vos panneaux ont produit plus que vous n'avez consommé sur ce tarif." if SOLAR else "")
            )

if REPART:
    with tab_rep[0]:
        ca, cb = CALOS
        gaz_cfg = next((c for c in COMPTEURS if core.type_de(c) == "gaz"), None)
        lignes, total = core.repartition(trame(ca), trame(cb), trame(gaz_cfg))
        A, B = ca["nom"], cb["nom"]
        st.caption(
            f"Période par période. Entre deux jours où « {A} » et « {B} » ont tous deux été photographiés, la part "
            "de chacun est l'avance de son décompteur divisée par l'avance des deux ; le gaz "
            "consommé entre ces deux jours (si le compteur de gaz a aussi été photographié ces jours-là) est partagé "
            "selon ces parts. Rien n'est estimé : un jour où il manque une photo n'est pas utilisé."
        )
        if total is None:
            st.info(
                f"Il faut au moins deux jours où « {A} » et « {B} » ont tous deux été photographiés. "
                "Photographiez les deux décompteurs (et le compteur de gaz) le même jour."
            )
        else:
            st.markdown(f"**Du {total['debut']:%d/%m/%Y} au {total['fin']:%d/%m/%Y}**")
            m1, m2, m3 = st.columns(3)
            m1.metric(A, pct(total["part_a"]), help=f"Avance du décompteur : {nombre(total['calo_a'], 'unités', 3)}")
            m2.metric(B, pct(total["part_b"]), help=f"Avance du décompteur : {nombre(total['calo_b'], 'unités', 3)}")
            m3.metric("Gaz consommé", nombre(total["gaz"], "m³", 2),
                      help="Écart réel d'index du compteur de gaz entre ces deux jours.")
            if total["gaz_a"] is not None:
                st.write(f"Soit **{nombre(total['gaz_a'], 'm³', 2)}** de gaz pour {A} "
                         f"et **{nombre(total['gaz_b'], 'm³', 2)}** pour {B}.")
            elif total["gaz"] is None:
                st.caption("Gaz : le compteur de gaz n'a pas été photographié ces deux jours-là.")
            if total["anomalie"]:
                st.warning("Un index de décompteur diminue : probable erreur de lecture, corrigez-la dans « Relevés ».")

            fig = go.Figure()
            lbl = lignes["debut"].dt.strftime("%d/%m/%y") + " → " + lignes["fin"].dt.strftime("%d/%m/%y")
            for col, part, name, color in (("calo_a", "part_a", A, COL_JOUR), ("calo_b", "part_b", B, COL_NUIT)):
                fig.add_bar(
                    x=lbl, y=lignes[col], name=name,
                    marker=dict(color=color, line=dict(color=SURFACE_GAP, width=2)),
                    customdata=lignes[[part]].astype(float) * 100,
                    hovertemplate=f"{name} : %{{y:,.3f}} unités (%{{customdata[0]:.1f}} %)<extra></extra>",
                )
            fig.update_xaxes(type="category")
            st.plotly_chart(style(fig, "Avance des décompteurs"), width="stretch")
            st.dataframe(
                pd.DataFrame({
                    "Du": lignes["debut"].dt.strftime("%d/%m/%Y"),
                    "Au": lignes["fin"].dt.strftime("%d/%m/%Y"),
                    "Jours": lignes["jours"],
                    f"Avance {A}": lignes["calo_a"].map(lambda v: nombre(v, "unités", 3)),
                    f"Avance {B}": lignes["calo_b"].map(lambda v: nombre(v, "unités", 3)),
                    f"Part {A}": lignes["part_a"].map(pct),
                    f"Part {B}": lignes["part_b"].map(pct),
                    "Gaz": lignes["gaz"].map(lambda v: nombre(v, "m³", 2)),
                    f"Gaz {A}": lignes["gaz_a"].map(lambda v: nombre(v, "m³", 2)),
                    f"Gaz {B}": lignes["gaz_b"].map(lambda v: nombre(v, "m³", 2)),
                }),
                hide_index=True, width="stretch",
            )

with tab_rel:
    st.write("Vérifiez les index lus, corrigez-les si besoin ou excluez une photo, puis enregistrez.")
    edit = st.data_editor(
        df.drop(columns=["id", "index_nuit"] if SIMPLE else ["id"]),
        column_config={
            "date": st.column_config.DatetimeColumn("Date", format="DD/MM/YYYY HH:mm"),
            "index_jour": st.column_config.NumberColumn(f"Index ({U})", format="%.3f") if SIMPLE
            else st.column_config.NumberColumn("Index jour (kWh)", format="%.1f"),
            "index_nuit": st.column_config.NumberColumn("Index nuit (kWh)", format="%.1f"),
            "numero": st.column_config.TextColumn("N° compteur", disabled=True),
            "confiance": st.column_config.TextColumn("Confiance", disabled=True),
            "remarque": st.column_config.TextColumn("Remarque"),
            "exclure": st.column_config.CheckboxColumn("Exclure"),
            "nom": st.column_config.TextColumn("Photo", disabled=True),
        },
        hide_index=True,
        width="stretch",
        num_rows="fixed",
        key=f"editor_{sel}",
    )
    if st.button("💾 Enregistrer les corrections"):
        for fid, (_, row) in zip(df["id"], edit.iterrows()):
            r = readings[fid]
            r["taken_at"] = pd.Timestamp(row["date"]).isoformat()
            lu = None if pd.isna(row["index_jour"]) else float(row["index_jour"])
            if SIMPLE:
                r["index"] = lu
            else:
                r["index_jour"] = lu
                r["index_nuit"] = None if pd.isna(row["index_nuit"]) else float(row["index_nuit"])
            r["remarque"] = row["remarque"]
            r["exclure"] = bool(row["exclure"])
        if sauver():
            st.success("Corrections enregistrées.")
            st.rerun()

    st.divider()
    labels = {f"{r['date']:%d/%m/%Y %H:%M} — {r['nom']}": r["id"] for _, r in df.iterrows()}
    choice = st.selectbox("Voir une photo", list(labels.keys())[::-1])
    path = core.PHOTOS_DIR / labels[choice]
    try:
        if not path.exists():  # version en ligne : la photo est reprise dans Google Drive
            with st.spinner("Chargement de la photo…"):
                data = drive.download(labels[choice])
            core.PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        from PIL import Image, ImageOps

        st.image(ImageOps.exif_transpose(Image.open(path)), width=500)
    except Exception:
        st.caption("Photo introuvable dans Google Drive (supprimée ?).")

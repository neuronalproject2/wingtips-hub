# Wingtips Hub : agrégateur d'actualités aéronautiques 100 % statique

Site sans base de données ni serveur. Un script Python (bibliothèque standard uniquement, rien à installer)
lit des flux RSS/Atom, classe les articles et génère des pages HTML statiques.

* **Catégories** : Aviation civile, Militaire, ULM & aviation légère, Réglementation.
  Chaque source a une catégorie par défaut, et des mots-clés (`categories.json`) ajoutent d'autres
  catégories (ex. un article Aerobuzz qui parle d'« ULM » et d'« EASA » apparaît aussi dans ULM et Réglementation).
* **Stockage** : `data/articles.json` (archive glissante de 45 jours), versionné dans le dépôt Git.
* **Sorties** (`public/`) : `index.html`, une page par catégorie, `sources.html` (état de chaque flux),
  un flux RSS par catégorie (`feed-legere.xml`…) pour s'abonner depuis un lecteur RSS, et `articles.json`.
* **4 langues d'interface** : français, anglais, allemand, néerlandais, avec un sélecteur FR · EN · DE · NL en haut.
  Chaque langue a son dossier (`public/fr/`, `public/en/`…) ; l'accueil choisit la langue du navigateur.
  Les textes sont dans `i18n.toml`. Les articles restent dans leur langue d'origine.
* **Liens utiles** : colonne de gauche en rubriques repliables (Météo, Navigation, Réglementation, Sécurité),
  entièrement définie dans `links.toml` (voir plus bas).
* **Soutenir** : petit bloc de don discret en bas de la colonne et dans le pied de page, avec QR code. Réglé dans `config.toml`.
* **Confort** : filtre texte instantané, filtre FR/EN, badge « nouveau » depuis la dernière visite, mode sombre.
  Tout reste lisible sans JavaScript.

## Essayer en local

```bash
python3 scripts/build.py                 # récupère les vrais flux
# puis ouvrir public/index.html dans un navigateur
python3 scripts/build.py --offline tests/fixtures   # test sans Internet avec des exemples
```

## Mise en ligne gratuite (GitHub Pages)

1. Créer un dépôt GitHub et y pousser ce dossier.
2. *Settings → Pages → Source* : **GitHub Actions**.
3. *Actions → Mise à jour des actus → Run workflow*. Ensuite c'est automatique toutes les heures.

Le site est alors à l'adresse `https://<utilisateur>.github.io/<dépôt>/`.

## Ajouter ou retirer une source

Éditer `sources.json` : `id`, `name`, `url` du flux, `lang`, `category`.
Pour désactiver une source sans la supprimer : `"enabled": false`.
Un flux en panne n'empêche jamais la génération : il apparaît simplement en ❌ sur la page Sources.

Astuce pour un sujet sans flux dédié : une recherche Google Actualités fournit un flux RSS,
`https://news.google.com/rss/search?q=VOTRE+RECHERCHE&hl=fr&gl=FR&ceid=FR:fr`.

## Modifier les liens utiles (`links.toml`)

Le fichier est commenté en tête. En résumé :

```toml
[[section]]                       # une rubrique repliable
title = { fr = "Météo", en = "Weather", de = "Wetter", nl = "Weer" }
open = true                       # dépliée à l'ouverture

  [[section.link]]                # un lien de cette rubrique
  label = "Windy"
  url   = "https://www.windy.com"
  note  = "vent, nuages"          # facultatif
```

* Ajouter un lien : copier un bloc `[[section.link]]` sous la bonne rubrique.
* Ajouter une rubrique : copier un bloc `[[section]]` avec ses liens. L'ordre du fichier est l'ordre d'affichage.
* `title`, `label` et `note` acceptent un simple texte ou une traduction par langue.
* Après un `git push`, le site se régénère tout seul en une minute environ.

## Dons (`config.toml`)

```toml
[donation]
enabled = true
url = "https://ko-fi.com/votre-nom"   # votre page Ko-fi, PayPal, Stripe…
qr  = true                            # affiche un QR code de cette adresse
```

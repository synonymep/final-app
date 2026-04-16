# SYNONYME PRIVE - Version 2

Application web de gestion pour SYNONYME PRIVE, centre de formation des langues et de la communication, multi-utilisateur, en ligne, avec rôles et permissions.

## Nouveautes de cette version
- suppression securisee par archivage + restauration
- export PDF reel pour recus, attestations, rapport du jour et statistiques
- module WhatsApp / SMS avec historique des envois
- statistiques avancees avec filtres par periode
- preparation au deploiement en ligne (Gunicorn, Render, .env)

## Fonctionnalites principales
- connexion multi-utilisateur
- roles et permissions (Direction, Secretaire, Professeur)
- gestion des etudiants
- gestion des professeurs
- matieres et niveaux
- groupes
- salles
- emploi du temps avec controle de conflit salle/professeur
- inscriptions
- presences / absences
- paiements
- recus imprimables + PDF
- attestations imprimables + PDF
- rapport du jour + PDF
- statistiques avancees + PDF
- rappels WhatsApp / SMS
- journal d activite

## Technologie
- Python
- Flask
- SQLite
- ReportLab (generation PDF)
- Requests (notifications via fournisseurs externes)

## Installation locale
```bash
cd language_center_mvp
python -m venv .venv
source .venv/bin/activate   # Linux / macOS
pip install -r requirements.txt
python app.py
```

Sous Windows PowerShell:
```powershell
cd language_center_mvp
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python app.py
```

Puis ouvrir:
- http://127.0.0.1:5000

## Comptes de test
- Direction: `admin / admin123`
- Secretaire: `secretariat / secret123`
- Professeur: `prof / prof123`

## WhatsApp / SMS
Sans fournisseur configure, le systeme fonctionne en mode apercu:
- WhatsApp : generation d un lien `wa.me`
- SMS : generation d un lien `sms:`

Pour un envoi reel, configure `.env` avec Twilio ou WhatsApp Cloud API.

## Deploiement en ligne
### Render
1. Pousser le projet sur GitHub.
2. Creer un nouveau service Web sur Render.
3. Utiliser le fichier `render.yaml` ou renseigner:
   - Build command: `pip install -r requirements.txt`
   - Start command: `gunicorn -w 2 -b 0.0.0.0:$PORT app:app`
4. Definir les variables d environnement de `.env.example`.

### Serveur VPS
```bash
pip install -r requirements.txt
gunicorn -w 2 -b 0.0.0.0:8000 app:app
```
Puis placer Nginx devant Gunicorn.

## Base de donnees
Le fichier SQLite est cree automatiquement dans:
- `instance/language_center.sqlite3`

## Fichiers importants
- `app.py` : logique principale
- `templates/` : interface
- `static/style.css` : styles
- `.env.example` : variables d environnement
- `render.yaml` : deploiement Render
- `Procfile` : lancement plateforme PaaS

## Version ajustee
- 2 creneaux hebdomadaires possibles par groupe
- carte d inscription eleve
- changement de mot de passe depuis le compte
- couleurs par professeur et groupe
- suppression securisee par archivage
- permissions professeurs et acces inscriptions/paiements adaptes
- interface redesign plus professionnelle sur le tableau de bord, l emploi du temps, les groupes, les professeurs et les formulaires

## Reprendre votre base existante
- garder votre fichier `instance/language_center.sqlite3`
- le copier dans le dossier `instance/` de ce projet avant de lancer `python app.py`
- si le dossier `instance/` est vide, laisser le fichier `README.txt` et ajouter votre base a cote

## Pack final unifie
Cette version rassemble :
- correctifs de logique metier (archivage, suppression d'inscription, prevention des doublons)
- ameliorations responsive mobile
- corrections de lisibilite et navigation

Pour conserver vos donnees, copiez votre fichier `instance/language_center.sqlite3` existant dans le dossier `instance/` avant de lancer l'application.

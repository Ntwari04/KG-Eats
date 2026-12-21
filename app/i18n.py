"""Words on screen in English and French.

Which screens: the customer's bottom bar, the More menu and the screens behind it. Other screens are still English only
and will follow. The French wording is a DRAFT: a native speaker must check it before real customers rely on it
(listed in docs/open-decisions.md). Kinyarwanda is not offered. The language a person picks is stored on their account
(users.language) and remembered in the ke_lang cookie, so it follows them to a new device when they sign in.
"""
LANGUAGES = {'en': 'English', 'fr': 'Français'}
DEFAULT = 'en'
COOKIE = 'ke_lang'
COOKIE_SECONDS = 365 * 24 * 3600

CATALOG = {
    'en': {
        'nav.label': 'Main', 'nav.home': 'Home', 'nav.orders': 'Orders', 'nav.cart': 'Cart', 'nav.more': 'More',
        'nav.dishes': 'Dishes', 'nav.active': '{n} active',
        'more.back': 'Back to More', 'more.account': 'Account', 'more.settings': 'App settings',
        'more.personal': 'Personal info', 'more.wallet': 'Wallet', 'more.address': 'Default delivery address',
        'more.reviews': 'Rating & review', 'more.notifications': 'Notifications', 'more.favourites': 'Favourite restaurants', 'more.language': 'Language', 'more.whatsapp': 'WhatsApp number',
        'more.about': 'About us', 'more.deliver': 'Deliver with Kigali Eats',
        'more.deliver_sub': 'Earn by delivering orders. You work for yourself.', 'more.logout': 'Log out',
        'more.soon': 'Coming soon', 'wallet.soon_title': 'The wallet is coming soon',
        'wallet.soon_body': 'For now you pay for your orders with mobile money at checkout.',
        'language.note': 'The bottom bar and the More screens change language. Other screens will follow.',
        'language.save': 'Save language', 'language.saved': 'Language updated',
        'language.error': 'Choose a language from the list.',
        'whatsapp.label': 'Your WhatsApp number', 'whatsapp.help': 'A Rwandan mobile number, for example 0788 123 456.',
        'whatsapp.none': 'No WhatsApp number saved yet', 'whatsapp.current': 'Saved number',
        'whatsapp.same': 'Use the same number as my account', 'whatsapp.save': 'Save number',
        'whatsapp.remove': 'Remove number', 'whatsapp.saved': 'WhatsApp number saved',
        'whatsapp.error': 'Enter a Rwandan mobile number such as 0788 123 456',
        'about.intro': 'Kigali Eats brings food from Kigali restaurants to your door. Independent couriers, who pass '
                       'our checks, deliver your orders.',
        'about.contact_title': 'Need help?', 'about.contact': 'Contact support on WhatsApp',
        'about.none': 'Support chat is not available yet.', 'about.privacy': 'Privacy notice',
    },
    'fr': {
        'nav.label': 'Principale', 'nav.home': 'Accueil', 'nav.orders': 'Commandes', 'nav.cart': 'Panier',
        'nav.more': 'Plus', 'nav.dishes': 'Plats', 'nav.active': '{n} en cours',
        'more.back': 'Retour à Plus', 'more.account': 'Compte', 'more.settings': "Paramètres de l'application",
        'more.personal': 'Informations personnelles', 'more.wallet': 'Portefeuille',
        'more.address': 'Adresse de livraison par défaut', 'more.reviews': 'Notes et avis', 'more.notifications': 'Notifications', 'more.favourites': 'Restaurants favoris',
        'more.language': 'Langue', 'more.whatsapp': 'Numéro WhatsApp', 'more.about': 'À propos de nous',
        'more.deliver': 'Livrez avec Kigali Eats',
        'more.deliver_sub': 'Gagnez de l’argent en livrant des commandes. Vous travaillez pour vous-même.',
        'more.logout': 'Se déconnecter',
        'more.soon': 'Bientôt disponible', 'wallet.soon_title': 'Le portefeuille arrive bientôt',
        'wallet.soon_body': 'Pour l’instant, vous payez vos commandes par mobile money à la caisse.',
        'language.note': 'La barre du bas et les écrans de Plus changent de langue. Les autres écrans suivront.',
        'language.save': 'Enregistrer la langue', 'language.saved': 'Langue mise à jour',
        'language.error': 'Choisissez une langue dans la liste.',
        'whatsapp.label': 'Votre numéro WhatsApp',
        'whatsapp.help': 'Un numéro mobile rwandais, par exemple 0788 123 456.',
        'whatsapp.none': 'Aucun numéro WhatsApp enregistré', 'whatsapp.current': 'Numéro enregistré',
        'whatsapp.same': 'Utiliser le même numéro que mon compte', 'whatsapp.save': 'Enregistrer le numéro',
        'whatsapp.remove': 'Supprimer le numéro', 'whatsapp.saved': 'Numéro WhatsApp enregistré',
        'whatsapp.error': 'Saisissez un numéro mobile rwandais, par exemple 0788 123 456',
        'about.intro': 'Kigali Eats apporte les plats des restaurants de Kigali jusqu’à votre porte. Des livreurs '
                       'indépendants, qui passent nos contrôles, livrent vos commandes.',
        'about.contact_title': 'Besoin d’aide ?', 'about.contact': 'Contacter l’assistance sur WhatsApp',
        'about.none': 'Le chat d’assistance n’est pas encore disponible.', 'about.privacy': 'Notice de confidentialité',
    },
}


def normalize(code):
    """The language code if it is exactly one we have, else English. Never raises."""
    return code if isinstance(code, str) and code in LANGUAGES else DEFAULT


def translator(code):
    """t(key): the phrase in this language, else the English one, else the key itself (a gap shows, never crashes)."""
    table = CATALOG[normalize(code)]
    return lambda key: table.get(key) or CATALOG[DEFAULT].get(key, key)

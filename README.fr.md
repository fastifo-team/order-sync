# De la boutique à la gestion

**Les commandes d'une boutique Shopify ou WooCommerce entrent toutes seules dans le logiciel de gestion : chacune une fois, et aucune oubliée, même après une panne.**

[English version](README.md). Une démonstration de [Fastifo](https://fastifo.com) : l'entreprise Orvane, ses boutiques et ses clients sont inventés.

![24 heures de commandes. Chaque fil va de l'achat dans la boutique à l'arrivée dans le logiciel ; les fils penchés ont dû attendre pendant que le logiciel se taisait](docs/fr.png)

## Ce que ça change

- **Personne ne recopie plus les commandes.** Client, produits, livraison et TVA arrivent dans le logiciel dès que la commande est payée.
- **Une panne ne coûte rien.** Dans cette démonstration, le logiciel se tait neuf heures pendant la nuit. Dix commandes attendent, puis partent toutes seules à son retour.
- **Ce que la boutique a oublié de dire est retrouvé.** Les messages d'une boutique peuvent se perdre : [Shopify le dit lui-même](https://shopify.dev/docs/apps/build/webhooks). Comparer la liste de la boutique et celle du logiciel fait ressortir les commandes manquantes, et les envoie.
- **Un doute va à une personne.** Produit inconnu, commande changée ou annulée trop tard, total qui ne tombe pas juste : la commande s'arrête, avec la raison et ce qu'il faut faire.

## Essayez de tout casser

Il faut Python 3.10 ou plus récent, et rien d'autre. Sous Windows, écrivez `python` au lieu de `python3`, et lancez une fois `pip install tzdata` : Windows n'a pas de liste des fuseaux horaires.

```bash
git clone https://github.com/fastifo-team/order-sync.git
cd order-sync
python3 app.py --lang fr
```

Ouvrez ensuite http://127.0.0.1:8000. Une rangée de boutons joue tout ce qui tourne mal dans la vraie vie :

| Vous cliquez sur | Ce qui se passe |
|---|---|
| Le logiciel s'arrête, puis Un client achète | La commande attend. Elle part au retour du logiciel |
| Sa réponse se perd | La commande est-elle arrivée ? Le connecteur demande avant de renvoyer : une commande, pas deux |
| Le même message arrive deux fois | Le deuxième ne change rien |
| Un message se perd | Comparer les deux listes retrouve la commande |
| Un produit inconnu | La commande s'arrête. Une personne dit une fois de quel produit il s'agit, et les suivantes passent |
| Un client annule | La commande est déjà dans le logiciel : une personne est chargée de l'y annuler |
| Une fausse commande | Elle n'est pas signée par la boutique : refusée |

![Une commande : ses lignes des deux côtés, ce qui lui est arrivé, et ce que la boutique a écrit](docs/detail-fr.png)

## Avec une vraie boutique

Les réglages sont dans l'environnement, jamais dans un fichier :

| Variable | Ce que c'est |
|---|---|
| `SHOPIFY_SECRET`, `WOOCOMMERCE_SECRET` | Le secret avec lequel la boutique signe ses messages. Un des deux suffit |
| `SOFTWARE_URL`, `SOFTWARE_TOKEN` | L'adresse du logiciel de gestion, et la clé pour lui parler |

`python3 app.py run` démarre le connecteur sur 127.0.0.1. Dans la boutique, ajoutez des webhooks pour les commandes créées et modifiées, vers l'adresse `/hooks/shopify` ou `/hooks/woocommerce`. C'est la seule adresse à ouvrir sur internet, car les pages n'ont pas de connexion. Avec nginx :

```nginx
location /hooks/ {
    proxy_pass http://127.0.0.1:8000;
}
```

Une fois par nuit, donnez-lui les listes que les boutiques fournissent par leur API :

```bash
python3 app.py compare shopify=shopify.json woocommerce=woocommerce.json --days 7
```

## Dans votre entreprise

[software.py](software.py) est le seul fichier qui connaît le logiciel de gestion. Nous l'écririons pour le vôtre, quel que soit son nom, du moment qu'il a une API ou accepte des fichiers.

Cette démonstration a été écrite d'après la documentation de Shopify et de WooCommerce, et testée avec des commandes dans leurs formats. Elle n'a pas encore été reliée à une vraie boutique. Elle connaît l'euro et les taux de TVA français. Les remboursements partiels ne sont pas transmis. La durée de conservation des coordonnées des clients se décide avec vous : ici, rien n'est effacé.

## À l'intérieur

Du Python, avec sa seule bibliothèque standard. Le code et ses commentaires sont en anglais.

| Fichier | Ce qu'il contient |
|---|---|
| [sources.py](sources.py) | Lit les messages des boutiques, et contrôle leur signature |
| [mapping.py](mapping.py) | Fait d'une commande un document du logiciel : codes, TVA, arrondis |
| [flow.py](flow.py) | Ce qui part, ce qui attend, ce qui demande une personne |
| [software.py](software.py) | Parle au logiciel de gestion |
| [store.py](store.py) | Les messages gardés mot pour mot, les commandes et leur histoire, dans SQLite |
| [app.py](app.py), [pages.py](pages.py), [texts.py](texts.py) | Les pages, en français et en anglais |
| [demo.py](demo.py) | Les boutiques et le logiciel inventés, avec une horloge que l'on peut avancer |
| [web.py](web.py), [i18n.py](i18n.py) | La petite base commune à nos démonstrations |

`python3 -m unittest` lance les 131 tests. Parmi eux : une coupure de courant juste avant le départ d'une commande, une autre juste après, et deux programmes qui prennent la même commande au même instant.

## Contact

Quelqu'un chez vous recopie des commandes d'un écran à l'autre ? [Écrivez-nous](https://fastifo.com/contact).

© 2026 Fastifo. Vous pouvez lire et exécuter ce code pour juger de notre travail. Pour tout autre usage, [demandez-nous](LICENSE).

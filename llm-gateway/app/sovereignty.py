"""Garde-fou de souveraineté : un point de terminaison qui reçoit des contenus internes doit être sur le réseau privé.
Ici : le service de chat RAG, à qui la passerelle envoie les questions des utilisateurs.

L'hôte est résolu, et on **refuse** si l'une de ses adresses n'est pas locale ou privée (boucle locale, RFC 1918,
lien local, ULA IPv6), ou si l'hôte ne se résout pas (impossible de vérifier : on refuse par prudence). Appelé au
démarrage de la passerelle (création du `Dispatcher`).
"""

import ipaddress
import socket
from urllib.parse import urlparse


class SovereigntyError(RuntimeError):
    """Le point de terminaison n'est pas sur une adresse privée : refus."""


def assert_local_endpoint(base_url: str) -> None:
    host = urlparse(base_url).hostname
    if not host:
        raise SovereigntyError(f"URL invalide : {base_url!r}")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as e:
        raise SovereigntyError(f"Hôte introuvable, souveraineté invérifiable : {host!r}") from e
    for *_, sockaddr in infos:
        ip = ipaddress.ip_address(sockaddr[0])
        if not (ip.is_loopback or ip.is_private or ip.is_link_local):
            raise SovereigntyError(
                f"{host!r} résout vers l'adresse publique {ip} : seules les adresses locales ou privées sont acceptées."
            )

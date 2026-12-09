from __future__ import annotations

from decimal import Decimal

from ..models import FareObservation, PromotionPost


def format_fare_alert(fare: FareObservation, evaluation: dict) -> str:
    outbound_stops = fare.transfers_outbound
    return_stops = fare.transfers_return
    route = f"{fare.origin} → {fare.destination} → {fare.origin}"
    price = _money(fare.total_price, fare.currency)
    per_person = _money(fare.price_per_person, fare.currency)
    stops = (
        f"Conexões: ida {outbound_stops if outbound_stops is not None else '?'}; "
        f"volta {return_stops if return_stops is not None else '?'}"
    )
    layovers = [*fare.layovers_outbound, *fare.layovers_return]
    if layovers:
        windows = ", ".join(f"{item.airport} {item.duration_minutes // 60}h{item.duration_minutes % 60:02d}" for item in layovers)
        stops += f"\nParadas: {windows}"
    baggage = "; ".join(fare.baggage_notes) if fare.baggage_notes else "Bagagem: condições não informadas"
    link = fare.link or "Consulte a fonte para confirmar a oferta."
    return (
        "✈️ Oportunidade de passagem\n"
        f"Rota: {route}\n"
        f"Datas: {fare.departure_date:%d/%m/%Y} – {fare.return_date:%d/%m/%Y} "
        f"({(fare.return_date - fare.departure_date).days} dias)\n"
        f"Preço total: {price} | por pessoa: {per_person}\n"
        f"Fonte: {fare.source} — consulta recente\n"
        f"{stops}\n"
        f"{baggage}\n"
        f"Motivo: abaixo do limite configurado ({_money(Decimal(evaluation['price_threshold']), fare.currency)})\n"
        f"Disponibilidade: preço observado recentemente; confirme no vendedor.\n"
        f"{link}"
    )


def format_promotion(post: PromotionPost) -> str:
    price = (
        f"Preço citado: {_money(post.mentioned_price, post.currency or 'BRL')}\n"
        if post.mentioned_price is not None
        else "Preço: não informado na publicação\n"
    )
    published = (
        f"Publicada: {post.published_at:%d/%m/%Y %H:%M UTC}\n"
        if post.published_at
        else "Data da publicação: não informada\n"
    )
    return (
        "📰 Promoção parcial — componente potencial da viagem\n"
        f"{post.title}\n"
        f"Destino identificado: {post.destination_match}\n"
        f"{price}{published}"
        "Verificação: publicação ainda não verificada como tarifa disponível.\n"
        f"Fonte: {post.source} | verificada: {post.discovered_at.isoformat()}\n{post.url}"
    )


def format_daily_digest(fares: list[FareObservation], promotions: list[PromotionPost]) -> str:
    lines = ["📊 Resumo diário Travel Deal Watcher"]
    if fares:
        lines.append("\nPreços indicativos:")
        for fare in sorted(fares, key=lambda item: item.price_per_person)[:10]:
            lines.append(
                f"• {fare.origin}–{fare.destination}, {fare.departure_date:%d/%m/%Y} a "
                f"{fare.return_date:%d/%m/%Y}: {_money(fare.price_per_person, fare.currency)}/pessoa "
                f"({fare.source}, {fare.confidence})"
            )
    if promotions:
        lines.append("\nPublicações recentes ainda não verificadas:")
        lines.extend(f"• {post.title}\n  {post.url}" for post in promotions[:10])
    if not fares and not promotions:
        lines.append("Nenhuma oportunidade nova registrada no período.")
    return "\n".join(lines)


def _money(value: Decimal, currency: str) -> str:
    if currency.upper() == "BRL":
        return f"R$ {value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{value:,.2f} {currency.upper()}"


def format_opportunity(opportunity) -> str:
    title = "✈️ Itinerário completo recomendado" if opportunity.recommended else "🔎 Combinação parcial — requer verificação"
    lines = [title, f"Estratégia: {opportunity.strategy}",
             f"Total internacional por pessoa: {_money(opportunity.total_brl, 'BRL')}",
             f"Comparação com deslocamentos estimados: {_money(opportunity.effective_brl, 'BRL')}",
             "Bagagem despachada: " + (_money(opportunity.baggage_total_brl, 'BRL') + " total com bagagem"
                                       if opportunity.baggage_total_brl is not None else "custo não confirmado")]
    for index, ticket in enumerate(opportunity.tickets, 1):
        segments = ticket.segments_outbound + ticket.segments_return
        airlines = ", ".join(dict.fromkeys(s.airline for s in segments if s.airline)) or "não informadas"
        lines.extend([
            f"Bilhete {index}: {ticket.origin} → {ticket.destination}; "
            f"volta {ticket.return_origin or ticket.destination} → {ticket.return_destination or ticket.origin}"
            if ticket.ticket_kind != "one_way" else f"Bilhete {index}: {ticket.origin} → {ticket.destination} (só ida)",
            f"Datas: {ticket.departure_date} / {ticket.return_date} | {_money(ticket.price_per_person, 'BRL')}",
            (f"Taxas adicionais conhecidas/pessoa: {_money(ticket.mandatory_extra_brl, 'BRL')}; "
            f"demais cobranças incluídas: {ticket.mandatory_costs_included}"),
            f"Companhias: {airlines} | proteção: {ticket.protection}",
            f"Fonte: {ticket.source} | {ticket.confidence} | verificação: {ticket.observed_at.isoformat()}",
            "Bagagem: " + ("; ".join(ticket.baggage_notes) or "condições não informadas"),
        ])
        for label, direction, duration in (("Ida", ticket.segments_outbound, ticket.duration_outbound_minutes),
                                            ("Volta", ticket.segments_return, ticket.duration_return_minutes)):
            if not direction:
                continue
            lines.append(f"{label}: {max(0, len(direction)-1)} conexões; duração {str(duration) + ' min' if duration is not None else 'não informada'}")
            for segment in direction:
                lines.append(f"  {segment.origin} {segment.departure_at} → {segment.destination} {segment.arrival_at}")
        lines.append(ticket.link or "Link de consulta não informado")
    lines.append("Bilhetes independentes: " + ("sim; imigração, bagagem e novo check-in a verificar" if len(opportunity.tickets) > 1 else "ver proteção acima"))
    for window in opportunity.connection_windows:
        lines.append(f"Intervalo: {window['airport']} {window['hours']}h; proteção {window['protection']}; "
                     f"troca de aeroporto: {window['airport_change']}")
    for stop in opportunity.stopovers:
        lines.append(f"Stopover {'confirmado' if stop['city_visit_confirmed'] else 'candidato'}: {stop['airport']}, "
                     f"{stop['nights']} noites ({stop['hours']}h); acesso à cidade/entrada requer confirmação")
    lines.extend("Posicionamento: " + item for item in opportunity.positioning)
    for transfer in opportunity.transfers:
        lines.append(f"Deslocamento externo: {transfer['route']}, {', '.join(transfer['modes'])}; "
                     f"R$ {transfer['cost_brl'] or '?'} / {transfer['hours'] or '?'}h; "
                     f"fronteira: {'sim' if transfer['border_crossing'] else 'não'}. {transfer['notes']}")
    lines.append(f"Pontuação: {opportunity.score}; " + ", ".join(f"{k}={v}" for k, v in opportunity.components.items()))
    lines.append("Motivos: " + "; ".join(opportunity.reasons))
    if opportunity.issues:
        lines.append("Pendências: " + "; ".join(opportunity.issues))
    if opportunity.warnings:
        lines.append("Observações: " + "; ".join(opportunity.warnings))
    lines.append("Preço observado; reconfirmar disponibilidade no vendedor. Custos turísticos não incluídos.")
    return "\n".join(lines)

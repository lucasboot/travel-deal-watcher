from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from ..complements import (
    INCOMPLETE,
    complement_suggestions,
    fresh_fares,
    is_inner,
    priced_comparisons,
)
from ..itineraries import evaluate_itinerary
from ..models import FareObservation, PromotionPost, WatcherConfig
from .flight_links import google_flights_url

# Presentation labels only; unknown airports keep their IATA code.
AIRPORT_CITIES = {
    "NAT": "Natal",
    "REC": "Recife",
    "GRU": "São Paulo",
    "GIG": "Rio de Janeiro",
    "SSA": "Salvador",
    "FOR": "Fortaleza",
    "SZX": "Shenzhen",
    "HKG": "Hong Kong",
    "CAN": "Guangzhou",
    "CKG": "Chongqing",
    "TFU": "Chengdu",
    "CTU": "Chengdu",
    "PEK": "Pequim",
    "PKX": "Pequim",
    "PVG": "Xangai",
    "SHA": "Xangai",
    "FCO": "Roma",
    "CDG": "Paris",
    "ORY": "Paris",
    "MAD": "Madri",
    "LIS": "Lisboa",
    "MXP": "Milão",
    "HAN": "Hanói",
    "SGN": "Ho Chi Minh",
    "IST": "Istambul",
    "DOH": "Doha",
    "DXB": "Dubai",
}
LABELS = {
    "protected": "conexão protegida identificada",
    "independent": "bilhetes independentes, sem proteção conjunta",
    "unknown": "proteção não confirmada",
    "cached_indicative": "preço indicativo em cache",
    "recent_query": "preço observado em consulta recente",
    "separate_tickets_disabled": "combinação de bilhetes independentes desabilitada",
    "budget_exceeded": "acima do orçamento máximo",
    "currency_not_brl": "preço em moeda diferente de reais",
    "passenger_or_cabin_mismatch": "passageiros ou classe diferentes da configuração",
    "fare_stale_or_unverified_timestamp": "tarifa antiga ou horário da consulta não verificado",
    "indicative_price": "preço indicativo, disponibilidade a confirmar",
    "mandatory_costs_unverified": "inclusão das taxas obrigatórias não confirmada",
    "ticket_details_missing": "detalhes dos voos incompletos",
    "ticket_outbound_route_mismatch": "rota de ida diverge dos trechos informados",
    "ticket_departure_date_mismatch": "data da ida diverge dos trechos informados",
    "ticket_return_route_mismatch": "rota de volta diverge dos trechos informados",
    "ticket_return_date_mismatch": "data da volta diverge dos trechos informados",
    "ticket_airport_change_unverified": "troca de aeroporto no bilhete não verificada",
    "ticket_segment_order_invalid": "ordem dos trechos do bilhete inválida",
    "airport_local_times_missing": "horários locais dos aeroportos incompletos",
    "international_trip_not_closed": "ida e volta internacionais incompletas",
    "departure_outside_window": "saída fora do período configurado",
    "trip_duration_out_of_range": "duração fora do intervalo configurado",
    "return_outside_window": "retorno fora do período configurado",
    "flight_chronology_invalid": "cronologia dos voos inválida",
    "overlapping_flights": "horários de voos sobrepostos",
    "arrival_after_preferred_date": "chegada à China a partir da data preferida",
    "arrival_before_preferred_date": "chegada à China antes da data preferida",
    "internal_transfer_buffer_insufficient": "tempo insuficiente para deslocamento interno",
    "airport_change_unverified": "troca de aeroporto não verificada",
    "connection_protection_unknown": "proteção da conexão não confirmada",
    "unsafe_connection": "intervalo de conexão abaixo do mínimo seguro",
    "china_visit_missing": "permanência na China não identificada",
    "checked_baggage_cost_unknown": "custo da bagagem despachada não informado",
    "price": "preço",
    "destination": "destino",
    "origin": "origem",
    "stopover": "stopover",
    "duration": "duração",
    "connections": "conexões",
    "protection": "proteção",
    "access": "deslocamentos adicionais",
    "quality": "qualidade dos dados",
    "arrival": "chegada",
}
PREFIX_LABELS = {
    "holiday_overlap": "permanência durante feriado bloqueado",
    "long_flight": "voo acima da duração preferida",
    "internal_transfer_unverified": "deslocamento interno não verificado",
    "self_transfer": "conexão por conta própria",
    "stopover_entry_and_city_access_unverified": "entrada no país e acesso à cidade a confirmar",
    "long_connection_not_preferred_stopover": "conexão longa fora dos stopovers preferidos",
    "regional_access_cost_unknown": "custo de acesso à região de interesse não informado",
    "conditional_destination_access_unverified": "acesso ao destino condicional não verificado",
    "regional_access_unknown": "acesso à região de interesse não informado",
}


def _airport(code: str) -> str:
    city = AIRPORT_CITIES.get(code)
    return f"{city} ({code})" if city else code


def _label(value: str) -> str:
    if value.startswith("budget_tier:"):
        tier = value.split(":", 1)[1]
        return {
            "excellent": "excelente oportunidade",
            "good": "boa oportunidade",
            "desired": "dentro do orçamento desejado",
            "maximum": "dentro do limite máximo",
        }.get(tier, tier)
    key, separator, detail = value.partition(":")
    if separator and key in PREFIX_LABELS:
        return f"{PREFIX_LABELS[key]}: {detail}"
    return LABELS.get(value, value.replace("_", " "))


def _money(value: Decimal, currency: str = "BRL") -> str:
    if currency.upper() == "BRL":
        return f"R$ {value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{value:,.2f} {currency.upper()}"


def _period(start: date, end: date) -> str:
    return f"{start:%d/%m/%Y} a {end:%d/%m/%Y} ({(end - start).days} dias)"


def _duration(minutes: int | None) -> str:
    return "duração não informada" if minutes is None else f"{minutes // 60}h{minutes % 60:02d}"


def _timestamp(value: datetime | None) -> str:
    if value is None:
        return "horário não informado"
    offset = f" UTC{value:%z}" if value.utcoffset() is not None else " (horário local informado)"
    return f"{value:%d/%m/%Y %H:%M}{offset}"


def _verified(value: datetime) -> str:
    if value.tzinfo is not None:
        return f"{value.astimezone(ZoneInfo('America/Fortaleza')):%d/%m/%Y %H:%M} (Fortaleza)"
    return _timestamp(value)


def _route(fare: FareObservation) -> list[str]:
    lines = [f"✈️ {_airport(fare.origin)} → {_airport(fare.destination)}"]
    if fare.ticket_kind != "one_way":
        lines.append(
            f"↩️ {_airport(fare.return_origin or fare.destination)} → "
            f"{_airport(fare.return_destination or fare.origin)}"
        )
    return lines


def _dates(fare: FareObservation) -> str:
    if fare.ticket_kind == "one_way":
        return f"📅 Saída: {fare.departure_date:%d/%m/%Y} · somente ida"
    return f"📅 Saída na ida → saída na volta: {_period(fare.departure_date, fare.return_date)}"


def _total_period(tickets: list[FareObservation]) -> str | None:
    # Arrival dates retain the destination's local calendar day. Do not infer
    # arrival from return_date, which represents the return flight's departure.
    directions = []
    for ticket in tickets:
        directions.append(ticket.segments_outbound)
        if ticket.ticket_kind != "one_way":
            directions.append(ticket.segments_return)
    if not directions or any(
        not direction or direction[-1].arrival_at is None for direction in directions
    ):
        return None
    arrivals = [direction[-1].arrival_at.date() for direction in directions]
    start = min(t.departure_date for t in tickets)
    finish = max(arrivals)
    return f"🗓 Período com chegada final: {_period(start, finish)}"


def _search_url(
    origin: str, destination: str, departure: date, returned: date | None = None, **preferences
) -> str:
    return google_flights_url(origin, destination, departure, returned, **preferences)


def _links(fare: FareObservation) -> list[str]:
    if fare.link:
        try:
            parsed = urlsplit(fare.link)
            google_search = parsed.hostname in {"www.google.com", "google.com"} and (
                parsed.path.startswith("/travel/flights")
            )
            if (
                parsed.scheme in {"http", "https"}
                and parsed.netloc
                and (not google_search or parse_qs(parsed.query).get("tfs"))
            ):
                return ["🔗 Consultar passagem na fonte:", fare.link]
        except ValueError:
            pass
    preferences = {
        "passengers": fare.passengers,
        "cabin_class": fare.cabin_class,
        "currency": fare.currency,
    }
    lines = ["🔎 Busca alternativa no Google Flights (mesma tarifa não garantida):"]
    open_jaw = (fare.return_origin or fare.destination) != fare.destination or (
        fare.return_destination or fare.origin
    ) != fare.origin
    if fare.ticket_kind == "multi_city" or open_jaw:
        for label, origin, destination, departure in (
            ("Ida", fare.origin, fare.destination, fare.departure_date),
            (
                "Volta",
                fare.return_origin or fare.destination,
                fare.return_destination or fare.origin,
                fare.return_date,
            ),
        ):
            lines.extend([f"{label}:", _search_url(origin, destination, departure, **preferences)])
    else:
        lines.append(
            _search_url(
                fare.origin,
                fare.destination,
                fare.departure_date,
                None if fare.ticket_kind == "one_way" else fare.return_date,
                **preferences,
            )
        )
    return lines


def _details(fare: FareObservation) -> list[str]:
    segments = fare.segments_outbound + fare.segments_return
    airlines = (
        ", ".join(dict.fromkeys(s.airline for s in segments if s.airline)) or "não informadas"
    )
    lines = ["Detalhes", f"Companhias: {airlines}"]
    directions = [
        (
            "Ida",
            fare.segments_outbound,
            fare.duration_outbound_minutes,
            fare.transfers_outbound,
            fare.layovers_outbound,
        )
    ]
    if fare.ticket_kind != "one_way":
        directions.append(
            (
                "Volta",
                fare.segments_return,
                fare.duration_return_minutes,
                fare.transfers_return,
                fare.layovers_return,
            )
        )
    for label, flights, duration, stops, layovers in directions:
        if stops is None and flights:
            stops = max(0, len(flights) - 1)
        count = (
            "conexões não informadas"
            if stops is None
            else ("sem conexões" if stops == 0 else f"{stops} conexão")
        )
        if stops is not None and stops > 1:
            count = f"{stops} conexões"
        lines.append(f"{label}: {_duration(duration)} · {count}")
        for flight in flights:
            lines.append(
                f"  {_airport(flight.origin)} → {_airport(flight.destination)}\n"
                f"  {_timestamp(flight.departure_at)} → {_timestamp(flight.arrival_at)}"
            )
        for layover in layovers:
            lines.append(
                f"  Conexão em {_airport(layover.airport)}: {_duration(layover.duration_minutes)}"
            )
    if fare.checked_baggage_brl is not None:
        lines.append(
            f"Bagagem despachada adicional por pessoa: "
            f"{_money(fare.checked_baggage_brl, fare.currency)}"
        )
    return lines


def _fare_block(fare: FareObservation) -> str:
    summary = [
        *_route(fare),
        "",
        _dates(fare),
        f"💰 Valor por pessoa: {_money(fare.price_per_person, fare.currency)}",
    ]
    total = _total_period([fare]) if fare.ticket_kind != "one_way" else None
    if total:
        summary.append(total)
    return "\n".join([*summary, "", *_links(fare), "", *_details(fare)])


def format_fare_alert(fare: FareObservation, evaluation: dict) -> str:
    return "\n\n".join(
        [
            "✈️ Oportunidade de passagem",
            _fare_block(fare),
            (
                f"Motivo: abaixo do limite configurado "
                f"({_money(Decimal(evaluation['price_threshold']), fare.currency)})"
            ),
            "Preço observado; confirme disponibilidade e condições no vendedor.",
        ]
    )


def format_promotion(post: PromotionPost) -> str:
    price = (
        _money(post.mentioned_price, post.currency or "BRL")
        if post.mentioned_price is not None
        else "não informado na publicação"
    )
    return "\n\n".join(
        [
            "📰 Promoção parcial — componente potencial da viagem",
            f"{post.title}\nDestino identificado: {post.destination_match}",
            f"💰 Preço citado: {price}",
            f"🔗 Consultar publicação:\n{post.url}",
            "Detalhes\nPublicação ainda não verificada como tarifa disponível.\n"
            f"Fonte: {post.source}\n"
            + (
                f"Publicada: {_verified(post.published_at)}\n"
                if post.published_at
                else "Data da publicação: não informada\n"
            )
            + f"Última verificação: {_verified(post.discovered_at)}",
        ]
    )


def _complement_line(item, home_airport: str) -> str:
    if item.fare is not None:
        price = _money(item.fare.price_per_person + item.fare.mandatory_extra_brl)
        status = "tarifa encontrada" if item.assessment.recommended else "preço parcial/indicativo"
        links = [line for line in _links(item.fare) if line.startswith(("https://", "http://"))]
    else:
        price, status = "preço a consultar", "datas sugeridas, horários a confirmar"
        link = google_flights_url(
            item.origin,
            item.destination,
            item.departure,
            item.returned,
            passengers=item.component.passengers,
            cabin_class=item.component.cabin_class,
        )
        links = [link]
    return_airport = (
        (item.fare.return_destination or item.fare.origin) if item.fare else item.origin
    )
    route = (
        f"{_airport(item.origin)} ↔ {_airport(item.destination)}"
        if return_airport == item.origin
        else f"{_airport(item.origin)} → {_airport(item.destination)} → {_airport(return_airport)}"
    )
    positioning = (
        " · exige posicionamento doméstico externo ao orçamento"
        if item.origin != home_airport or return_airport != home_airport
        else ""
    )
    lines = [
        (
            f"🇧🇷 {route} · "
            f"{item.departure:%d/%m} a {item.returned:%d/%m} · {price} · {status}{positioning}"
        ),
        *(f"🔗 {link}" for link in links),
    ]
    if item.assessment is not None:
        label = "Total combinado" if item.assessment.recommended else "Total combinado parcial"
        lines.append(f"{label}: {_money(item.assessment.total_brl)} por pessoa")
    else:
        lines.append(
            f"Orçamento restante para esse bilhete: até {_money(item.remaining_brl)} por pessoa"
        )
    return "\n".join(lines)


def _price_research(inner: FareObservation, comparisons) -> str:
    lines = [
        "📋 Comparação de preços — itinerários ainda não recomendados",
        (
            f"{_airport(inner.origin)} ↔ {_airport(inner.destination)} · "
            f"{_period(inner.departure_date, inner.return_date)} · "
            f"{_money(inner.price_per_person + inner.mandatory_extra_brl)} por pessoa"
        ),
        *_links(inner),
        "",
    ]
    for item in comparisons:
        hard = set(item.assessment.issues) - INCOMPLETE
        if "budget_exceeded" in hard:
            status = "acima do orçamento"
        elif "unsafe_connection" in hard:
            status = "conexões fora dos mínimos configurados; não recomendado"
        elif hard:
            status = "incompatibilidade logística; não recomendado"
        else:
            status = "validação ainda incompleta"
        lines.extend(
            [
                (
                    f"🇧🇷 {_airport(item.origin)} ↔ {_airport(item.destination)} · "
                    f"{item.departure:%d/%m} a {item.returned:%d/%m} · "
                    f"{_money(item.fare.price_per_person + item.fare.mandatory_extra_brl)} · "
                    f"total parcial {_money(item.assessment.total_brl)} · {status}"
                ),
                *(
                    f"🔗 {line}"
                    for line in _links(item.fare)
                    if line.startswith(("https://", "http://"))
                ),
                "",
            ]
        )
    lines.append(
        "Valores encontrados para comparação, sem recomendação de compra. "
        "Tarifas indicativas e taxas não confirmadas podem alterar o total."
    )
    return "\n".join(lines)


def format_daily_digest(
    fares: list[FareObservation],
    promotions: list[PromotionPost],
    *,
    config: WatcherConfig | None = None,
    all_fares: list[FareObservation] | None = None,
) -> str:
    blocks = ["📊 Resumo diário Travel Deal Watcher"]
    pool = all_fares if all_fares is not None else fares
    if config is not None and config.journey.enabled:
        fares = fresh_fares(fares, config)
        pool = fresh_fares(pool, config)
    candidates = []
    pending = 0
    for fare in sorted(fares, key=lambda item: item.price_per_person):
        complement = None
        assessment = None
        if config is not None and config.journey.enabled:
            if is_inner(fare, config):
                suggestions = complement_suggestions(fare, pool, config)
                priced = [item for item in suggestions if item.fare is not None]
                if not priced:
                    pending += 1
                    continue
                complement = priced[0]
                assessment = complement.assessment
            elif (
                fare.origin in {origin.code for origin in config.origins}
                and fare.destination in config.journey.destination_priority
            ):
                assessment = evaluate_itinerary([fare], config)
                if set(assessment.issues) - INCOMPLETE:
                    continue
            else:
                # An isolated Brazil-Europe fare is not a priced journey to China.
                continue
        block = _fare_block(fare)
        if complement is not None:
            head, details = block.split("\n\nDetalhes", 1)
            block = (
                head
                + "\n\n"
                + _complement_line(complement, config.journey.home_airport)
                + "\n\nDetalhes"
                + details
            )
        rank = (
            (not assessment.recommended, -assessment.score, assessment.total_brl)
            if assessment is not None
            else (True, 0, fare.price_per_person)
        )
        candidates.append((rank, block))
    offers = [block for _, block in sorted(candidates, key=lambda item: item[0])[:10]]
    if offers:
        blocks.append("Preços observados/indicativos — confirme disponibilidade no vendedor.")
        blocks.extend(offers)
    if pending and not offers and config is not None:
        for fare in sorted(fares, key=lambda item: item.price_per_person):
            comparisons = priced_comparisons(fare, pool, config)
            if comparisons:
                blocks.append(_price_research(fare, comparisons))
                break
    if pending:
        blocks.append(
            f"Em análise: {pending} componentes para a China ainda sem combinação "
            "de ida e volta compatível com orçamento e conexões. Não são ofertas completas."
        )
    if promotions:
        blocks.append("Publicações recentes ainda não verificadas:")
        blocks.extend(format_promotion(post) for post in promotions[:10])
    if not offers and not promotions and not pending:
        blocks.append("Nenhuma oportunidade nova registrada no período.")
    return "\n\n".join(blocks)


def _journey_route(tickets: list[FareObservation]) -> str:
    legs = []
    for ticket in tickets:
        legs.append((ticket.departure_date, ticket.origin, ticket.destination))
        if ticket.ticket_kind != "one_way":
            legs.append(
                (
                    ticket.return_date,
                    ticket.return_origin or ticket.destination,
                    ticket.return_destination or ticket.origin,
                )
            )
    # Keep ticket endpoint routes visible even when the same day has multiple legs.
    return "\n".join(
        f"{_airport(origin)} → {_airport(destination)}"
        for _, origin, destination in sorted(legs, key=lambda leg: leg[0])
    )


def format_opportunity(opportunity) -> str:
    title = (
        "✈️ Itinerário completo recomendado"
        if opportunity.recommended
        else "🔎 Combinação parcial — requer verificação"
    )
    blocks = [title, _journey_route(opportunity.tickets)]
    period = _total_period(opportunity.tickets)
    if period:
        blocks.append(period)
    blocks.append(f"💰 Total internacional por pessoa: {_money(opportunity.total_brl)}")
    blocks.extend(
        f"Bilhete {index}\n{_fare_block(ticket)}"
        for index, ticket in enumerate(opportunity.tickets, 1)
    )
    logistics = [
        "Logística e custos adicionais",
        f"Comparação com deslocamentos estimados: {_money(opportunity.effective_brl)}",
        "Bagagem despachada: "
        + (
            f"{_money(opportunity.baggage_total_brl)} total com bagagem"
            if opportunity.baggage_total_brl is not None
            else "custo não confirmado"
        ),
        "Bilhetes independentes: "
        + (
            "sim; imigração, bagagem e novo check-in a verificar"
            if len(opportunity.tickets) > 1
            else "ver proteção do bilhete acima"
        ),
    ]
    for window in opportunity.connection_windows:
        logistics.append(
            f"Intervalo em {_airport(window['airport'])}: {window['hours']}h · "
            f"{_label(window['protection'])} · troca de aeroporto: "
            f"{'sim' if window['airport_change'] else 'não'}"
        )
    for stop in opportunity.stopovers:
        logistics.append(
            f"Stopover {'confirmado' if stop['city_visit_confirmed'] else 'candidato'}"
            f" em {_airport(stop['airport'])}: {stop['nights']} noites "
            f"({stop['hours']}h)\nEntrada no país e acesso à cidade a confirmar."
        )
    logistics.extend("Posicionamento: " + item for item in opportunity.positioning)
    for transfer in opportunity.transfers:
        cost = (
            "custo não informado"
            if transfer["cost_brl"] is None
            else _money(Decimal(str(transfer["cost_brl"])))
        )
        hours = "tempo não informado" if transfer["hours"] is None else f"{transfer['hours']}h"
        logistics.append(
            f"Deslocamento externo: {transfer['route']} · "
            f"{', '.join(transfer['modes'])}\n{cost} · {hours} · "
            f"travessia de fronteira: {'sim' if transfer['border_crossing'] else 'não'}\n"
            f"{transfer['notes']}"
        )
    blocks.append("\n".join(logistics))
    strategies = {
        "A": "passagem completa",
        "B": "combinação de passagens de ida e volta",
        "C": "multidestinos ou trechos independentes",
        "D": "stopover asiático",
        "E": "posicionamento doméstico",
    }
    strategy = " + ".join(strategies.get(key, key) for key in opportunity.strategy.split("+"))
    blocks.append(
        "Classificação\n"
        + f"Estratégia: {strategy}\n"
        + f"Pontuação: {opportunity.score}\n"
        + " · ".join(f"{_label(k)}: {v}" for k, v in opportunity.components.items())
        + "\nMotivos: "
        + "; ".join(_label(reason) for reason in opportunity.reasons)
    )
    if opportunity.issues:
        blocks.append("⚠️ Pendências\n" + "\n".join("• " + _label(x) for x in opportunity.issues))
    if opportunity.warnings:
        blocks.append("Observações\n" + "\n".join("• " + _label(x) for x in opportunity.warnings))
    blocks.append(
        "Preço observado; reconfirmar disponibilidade no vendedor. Custos turísticos não incluídos."
    )
    return "\n\n".join(blocks)

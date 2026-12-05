package com.trollm.app

import java.net.URI

internal fun receiverEndpoint(input: String): String {
    val uri = URI(input.trim()).normalize()
    require(uri.scheme.equals("https", ignoreCase = true) && uri.host != null &&
        uri.rawUserInfo == null && uri.rawQuery == null && uri.rawFragment == null &&
        (uri.rawPath.isEmpty() || uri.rawPath == "/") && uri.port in -1..65535 && uri.port != 0)
    return URI("https", null, uri.host.lowercase(), if (uri.port == 443) -1 else uri.port,
        null, null, null).toASCIIString()
}

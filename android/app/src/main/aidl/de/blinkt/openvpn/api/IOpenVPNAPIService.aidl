// Interop contract only: the public external API of OpenVPN for Android
// (de.blinkt.openvpn), declared here so this app's Binder calls land on the
// same transaction ids. No implementation code from that project is used.
package de.blinkt.openvpn.api;

import de.blinkt.openvpn.api.APIVpnProfile;
import android.content.Intent;

interface IOpenVPNAPIService {
    List<APIVpnProfile> getProfiles();
    void startProfile(String profileUUID);
    boolean addVPNProfile(String name, String config);
    void startVPN(in String inlineconfig);
    Intent prepare(in String packagename);
    Intent prepareVPNService();
    void disconnect();
}

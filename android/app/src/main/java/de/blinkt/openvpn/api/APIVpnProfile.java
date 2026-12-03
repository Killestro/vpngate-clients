package de.blinkt.openvpn.api;

import android.os.Parcel;
import android.os.Parcelable;

/**
 * Wire shape of the profile object returned by OpenVPN for Android's external
 * API. This app never lists profiles (it starts tunnels from an inline profile),
 * so it only has to marshal the same three fields in the same order.
 */
public class APIVpnProfile implements Parcelable {
    public final String mUUID;
    public final boolean mUserEditable;
    public final String mName;

    public APIVpnProfile(String uuid, String name, boolean userEditable) {
        mUUID = uuid;
        mName = name;
        mUserEditable = userEditable;
    }

    protected APIVpnProfile(Parcel in) {
        mUUID = in.readString();
        mUserEditable = in.readInt() != 0;
        mName = in.readString();
    }

    public static final Creator<APIVpnProfile> CREATOR = new Creator<APIVpnProfile>() {
        @Override
        public APIVpnProfile createFromParcel(Parcel in) {
            return new APIVpnProfile(in);
        }

        @Override
        public APIVpnProfile[] newArray(int size) {
            return new APIVpnProfile[size];
        }
    };

    @Override
    public int describeContents() {
        return 0;
    }

    @Override
    public void writeToParcel(Parcel dest, int flags) {
        dest.writeString(mUUID);
        dest.writeInt(mUserEditable ? 1 : 0);
        dest.writeString(mName);
    }
}
